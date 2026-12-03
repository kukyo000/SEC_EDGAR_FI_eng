import re
from pathlib import Path
from typing import Any

import duckdb
import yaml

from src.config import config
from src.logging_setup import get_logger

# Run via: python -m src.text_to_sql.schema_builder

logger = get_logger(__name__)

SCHEMA_NAME = "marts"

LOOKUP_COLUMNS: dict[str, tuple[str, ...]] = {
    "dim_company": ("ticker", "company_name", "sector"),
    "dim_metric": ("metric_name", "mart_table", "unit"),
}

RANGE_COLUMNS: tuple[str, ...] = ("fiscal_year",)

REF_PATTERN = re.compile(r"ref\(\s*['\"](\w+)['\"]\s*\)")

# Explicit primary keys for dimension tables (DAIL-SQL code representation).
# If a key name differs in dbt, _resolve_primary_keys() falls back to dbt YAML unique+not_null tests.
PRIMARY_KEYS: dict[str, tuple[str, ...]] = {
    "dim_company": ("cik",),
    "dim_metric": ("metric_name",),
}

MAX_LOOKUP_VALUES = 60


def _resolve_marts_dir() -> Path:
    """Locate the dbt marts directory from config or common project paths."""
    configured = getattr(config, "MARTS_DIR", None)
    if configured and Path(configured).is_dir():
        return Path(configured)

    candidates = (
        config.project_root / "dbt_project" / "models" / "marts",
        config.project_root / "models" / "marts",
        config.project_root / "transform" / "models" / "marts",
    )
    for path in candidates:
        if path.is_dir():
            return path

    raise FileNotFoundError(
        f"Could not locate dbt marts directory. Checked: {[str(p) for p in candidates]}"
    )


def _resolve_prompts_dir() -> Path:
    """Locate or create the prompts output directory."""
    prompts_dir = Path(getattr(config, "PROMPTS_DIR", config.project_root /"src"/"text_to_sql"/"prompts"))
    prompts_dir.mkdir(parents=True, exist_ok=True)
    return prompts_dir


def _clean_doc(text: Any) -> str:
    """Collapse multi-line YAML descriptions into a single-line SQL comment string."""
    if not text:
        return ""
    return " ".join(str(text).split())


def load_dbt_metadata(
    marts_dir: Path,
) -> tuple[dict[str, str], dict[tuple[str, str], str], dict[str, list[str]]]:
    """Parse dbt marts YAML files for table docs, column docs, and tested unique columns."""
    table_docs: dict[str, str] = {}
    col_docs: dict[tuple[str, str], str] = {}
    yaml_unique_cols: dict[str, list[str]] = {}

    yml_files = sorted(marts_dir.glob("*.yml")) + sorted(marts_dir.glob("*.yaml"))
    if not yml_files:
        logger.warning("No YAML files found in %s; comments will be omitted.", marts_dir)
        return table_docs, col_docs, yaml_unique_cols

    for yml_path in yml_files:
        raw = yaml.safe_load(yml_path.read_text(encoding="utf-8")) or {}
        for model in raw.get("models", []):
            model_name = model.get("name")
            if not model_name:
                continue

            t_doc = _clean_doc(model.get("description"))
            if t_doc:
                table_docs[model_name] = t_doc

            for col in model.get("columns", []):
                col_name = col.get("name")
                if not col_name:
                    continue

                c_doc = _clean_doc(col.get("description"))
                if c_doc:
                    col_docs[(model_name, col_name)] = c_doc

                tests = col.get("tests") or col.get("data_tests") or []
                test_names = {
                    t if isinstance(t, str) else next(iter(t.keys()), "")
                    for t in tests
                }
                if "unique" in test_names:
                    yaml_unique_cols.setdefault(model_name, []).append(col_name)

    logger.info(
        "Loaded dbt YAML metadata: %d table descriptions, %d column descriptions.",
        len(table_docs),
        len(col_docs),
    )
    return table_docs, col_docs, yaml_unique_cols


def get_mart_tables(conn: duckdb.DuckDBPyConnection) -> list[str]:
    """Return sorted mart table names from DuckDB (dimensions first, then facts)."""
    rows = conn.execute(
        """
        SELECT table_name
        FROM information_schema.tables
        WHERE table_schema = ?
          AND table_type = 'BASE TABLE'
        """,
        [SCHEMA_NAME],
    ).fetchall()

    tables = [row[0] for row in rows]
    # Place dim_* tables before fct_* tables so PKs appear before FKs in the prompt
    tables.sort(key=lambda name: (0 if name.startswith("dim_") else 1, name))
    return tables


def get_table_columns(
    conn: duckdb.DuckDBPyConnection, table_name: str
) -> list[tuple[str, str, bool]]:
    """Return (column_name, data_type, is_nullable) ordered by ordinal position."""
    rows = conn.execute(
        """
        SELECT column_name, data_type, is_nullable
        FROM information_schema.columns
        WHERE table_schema = ?
          AND table_name = ?
        ORDER BY ordinal_position
        """,
        [SCHEMA_NAME, table_name],
    ).fetchall()

    return [(col, dtype, nullable == "YES") for col, dtype, nullable in rows]


def _resolve_primary_keys(
    table_name: str,
    actual_cols: set[str],
    yaml_unique_cols: dict[str, list[str]],
) -> tuple[str, ...]:
    """Resolve verified primary key column(s) for a table."""
    configured = PRIMARY_KEYS.get(table_name, ())
    if configured and all(col in actual_cols for col in configured):
        return configured

    # Fallback: use columns marked `unique` in dbt YAML that exist in DuckDB
    inferred = [col for col in yaml_unique_cols.get(table_name, []) if col in actual_cols]
    if inferred:
        return tuple(inferred)

    return ()


def infer_foreign_keys(
    table_name: str,
    actual_cols: set[str],
    marts_dir: Path,
    resolved_pks: dict[str, tuple[str, ...]],
) -> list[tuple[str, str, str]]:
    """
    Parse ref('...') calls in the dbt SQL model to infer foreign keys.
    Returns list of (local_col, ref_table, ref_col).
    """
    sql_path = marts_dir / f"{table_name}.sql"
    if not sql_path.is_file():
        logger.warning("SQL model file not found for %s at %s", table_name, sql_path)
        return []

    sql_text = sql_path.read_text(encoding="utf-8")
    referenced_models = list(dict.fromkeys(REF_PATTERN.findall(sql_text)))

    foreign_keys: list[tuple[str, str, str]] = []
    for ref_model in referenced_models:
        if ref_model == table_name:
            continue
        target_pks = resolved_pks.get(ref_model, ())
        for pk_col in target_pks:
            if pk_col in actual_cols:
                foreign_keys.append((pk_col, ref_model, pk_col))

    return foreign_keys


def fetch_lookup_values(
    conn: duckdb.DuckDBPyConnection, table_name: str, col_name: str
) -> list[Any]:
    """Fetch sorted distinct non-null values for a low-cardinality lookup column."""
    rows = conn.execute(
        f"""
        SELECT DISTINCT "{col_name}"
        FROM "{SCHEMA_NAME}"."{table_name}"
        WHERE "{col_name}" IS NOT NULL
        ORDER BY 1
        LIMIT {MAX_LOOKUP_VALUES + 1}
        """
    ).fetchall()

    values = [row[0] for row in rows]
    if len(values) > MAX_LOOKUP_VALUES:
        logger.warning(
            "%s.%s has >%d distinct values; truncating lookup list in schema prompt.",
            table_name,
            col_name,
            MAX_LOOKUP_VALUES,
        )
        return values[:MAX_LOOKUP_VALUES]
    return values


def fetch_column_range(
    conn: duckdb.DuckDBPyConnection, table_name: str, col_name: str
) -> tuple[Any, Any] | None:
    """Fetch (min, max) bounds for numeric/year range columns."""
    row = conn.execute(
        f"""
        SELECT MIN("{col_name}"), MAX("{col_name}")
        FROM "{SCHEMA_NAME}"."{table_name}"
        WHERE "{col_name}" IS NOT NULL
        """
    ).fetchone()

    if not row or row[0] is None or row[1] is None:
        return None
    return row[0], row[1]


def format_table_ddl(
    conn: duckdb.DuckDBPyConnection,
    table_name: str,
    columns: list[tuple[str, str, bool]],
    table_docs: dict[str, str],
    col_docs: dict[tuple[str, str], str],
    pk_cols: tuple[str, ...],
    fk_defs: list[tuple[str, str, str]],
) -> str:
    """Render a single DAIL-SQL CREATE TABLE block with keys, descriptions, and allowed values."""
    lines: list[str] = []

    if table_name in table_docs:
        lines.append(f"-- {table_docs[table_name]}")

    lines.append(f"CREATE TABLE {SCHEMA_NAME}.{table_name} (")

    body_entries: list[tuple[str, str]] = []
    allowed_lookups = set(LOOKUP_COLUMNS.get(table_name, ()))

    for col_name, data_type, is_nullable in columns:
        null_sql = "" if is_nullable else " NOT NULL"
        definition = f"    {col_name} {data_type}{null_sql}"

        comment_parts: list[str] = []
        base_doc = col_docs.get((table_name, col_name))
        if base_doc:
            comment_parts.append(base_doc)

        if col_name in allowed_lookups:
            values = fetch_lookup_values(conn, table_name, col_name)
            if values:
                comment_parts.append(f"allowed: {values}")

        if col_name in RANGE_COLUMNS:
            bounds = fetch_column_range(conn, table_name, col_name)
            if bounds:
                comment_parts.append(f"range: {bounds[0]}..{bounds[1]}")

        comment_suffix = f" -- {' | '.join(comment_parts)}" if comment_parts else ""
        body_entries.append((definition, comment_suffix))

    if pk_cols:
        pk_list = ", ".join(pk_cols)
        body_entries.append((f"    PRIMARY KEY ({pk_list})", ""))

    for local_col, ref_table, ref_col in fk_defs:
        body_entries.append(
            (f"    FOREIGN KEY ({local_col}) REFERENCES {SCHEMA_NAME}.{ref_table}({ref_col})", "")
        )

    for idx, (definition, comment_suffix) in enumerate(body_entries):
        comma = "," if idx < len(body_entries) - 1 else ""
        lines.append(f"{definition}{comma}{comment_suffix}")

    lines.append(");")
    return "\n".join(lines)


def build_schema(output_path: Path | None = None) -> str:
    """
    Build the DAIL-SQL code-representation schema for the DuckDB `marts` tables,
    persist it to disk, and return the schema string.
    """
    db_path = Path(config.DB_FILE_PATH)
    if not db_path.is_file():
        raise FileNotFoundError(f"DuckDB warehouse not found at {db_path}")

    marts_dir = _resolve_marts_dir()
    target_path = Path(output_path) if output_path else _resolve_prompts_dir() / "sec_schema.sql"
    target_path.parent.mkdir(parents=True, exist_ok=True)

    logger.info("Building DAIL-SQL schema from %s (schema=%s)", db_path, SCHEMA_NAME)
    table_docs, col_docs, yaml_unique_cols = load_dbt_metadata(marts_dir)

    conn = duckdb.connect(str(db_path), read_only=True)
    try:
        tables = get_mart_tables(conn)
        if not tables:
            raise RuntimeError(f"No tables found in DuckDB schema '{SCHEMA_NAME}'. Run dbt first.")

        logger.info("Discovered %d mart tables: %s", len(tables), tables)

        # Pass 1: introspect columns and resolve primary keys across all tables first
        table_columns: dict[str, list[tuple[str, str, bool]]] = {}
        resolved_pks: dict[str, tuple[str, ...]] = {}

        for table_name in tables:
            cols = get_table_columns(conn, table_name)
            table_columns[table_name] = cols
            col_names = {c[0] for c in cols}
            resolved_pks[table_name] = _resolve_primary_keys(
                table_name, col_names, yaml_unique_cols
            )

        # Pass 2: infer foreign keys and format CREATE TABLE statements
        ddl_blocks: list[str] = []
        total_cols = 0
        for table_name in tables:
            cols = table_columns[table_name]
            total_cols += len(cols)
            col_names = {c[0] for c in cols}
            fk_defs = infer_foreign_keys(table_name, col_names, marts_dir, resolved_pks)

            ddl = format_table_ddl(
                conn=conn,
                table_name=table_name,
                columns=cols,
                table_docs=table_docs,
                col_docs=col_docs,
                pk_cols=resolved_pks[table_name],
                fk_defs=fk_defs,
            )
            ddl_blocks.append(ddl)

        schema_text = "\n\n".join(ddl_blocks) + "\n"
    finally:
        conn.close()
        logger.info("Closed read-only DuckDB connection.")

    # Atomic write so prompts/sec_schema.sql is never half-written
    tmp_path = target_path.with_name(target_path.name + ".tmp")
    tmp_path.write_text(schema_text, encoding="utf-8")
    tmp_path.replace(target_path)

    logger.info(
        "Saved schema (%d tables, %d columns, %d chars) to %s",
        len(tables),
        total_cols,
        len(schema_text),
        target_path,
    )
    return schema_text


if __name__ == "__main__":
    print(build_schema())