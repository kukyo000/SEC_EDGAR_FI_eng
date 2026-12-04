import re
from contextlib import closing
from pathlib import Path
from typing import Any

import duckdb
import yaml

from src.config import config
from src.logging_setup import get_logger

# Run via: python -m src.text_to_sql.schema_builder

logger = get_logger(__name__)

SCHEMA_NAME = "marts"
# Low-cardinality columns whose distinct values are listed in the prompt as `allowed: [...]`
LOOKUP_COLUMNS = {
    "dim_company": ("ticker", "company_name", "sector"),
    "dim_metric": ("metric_name", "mart_table", "unit"),
}
RANGE_COLUMNS = ("fiscal_year",)
REF_PATTERN = re.compile(r"ref\(\s*['\"](\w+)['\"]\s*\)")
# Explicit dimension PKs; if a name differs in dbt, falls back to dbt YAML `unique` tests
PRIMARY_KEYS = {"dim_company": ("cik",), "dim_metric": ("metric_name",)}
MAX_LOOKUP_VALUES = 60


def _resolve_marts_dir() -> Path:
    """Locate the dbt marts directory from config or common project paths."""
    configured = getattr(config, "MARTS_DIR", None)
    candidates = [Path(configured)] if configured else []
    candidates += [config.project_root / p / "models" / "marts" for p in ("dbt_project", ".", "transform")]
    for path in candidates:
        if path.is_dir():
            return path
    raise FileNotFoundError(f"Could not locate dbt marts directory. Checked: {[str(p) for p in candidates]}")


def load_dbt_metadata(marts_dir: Path):
    """Parse dbt marts YAML: table docs, column docs, and columns with a `unique` test."""
    table_docs: dict[str, str] = {}
    col_docs: dict[tuple[str, str], str] = {}
    unique_cols: dict[str, list[str]] = {}
    clean = lambda text: " ".join(str(text or "").split())  # noqa: E731  one-line SQL comment

    for yml in sorted(marts_dir.glob("*.y*ml")):
        for model in (yaml.safe_load(yml.read_text(encoding="utf-8")) or {}).get("models", []):
            name = model["name"]
            if doc := clean(model.get("description")):
                table_docs[name] = doc
            for col in model.get("columns", []):
                if doc := clean(col.get("description")):
                    col_docs[(name, col["name"])] = doc
                tests = col.get("tests") or col.get("data_tests") or []
                if "unique" in {t if isinstance(t, str) else next(iter(t), "") for t in tests}:
                    unique_cols.setdefault(name, []).append(col["name"])
    logger.info("Loaded dbt YAML metadata: %d table docs, %d column docs.", len(table_docs), len(col_docs))
    return table_docs, col_docs, unique_cols


def _primary_keys(table: str, cols: set[str], unique_cols: dict[str, list[str]]) -> tuple[str, ...]:
    configured = PRIMARY_KEYS.get(table, ())
    if configured and set(configured) <= cols:
        return configured
    return tuple(c for c in unique_cols.get(table, []) if c in cols)


def infer_foreign_keys(table: str, cols: set[str], marts_dir: Path, pks: dict[str, tuple[str, ...]]):
    """Infer (local_col, ref_table, ref_col) from ref('...') calls in the dbt SQL model."""
    sql_path = marts_dir / f"{table}.sql"
    if not sql_path.is_file():
        logger.warning("SQL model file not found for %s at %s", table, sql_path)
        return []
    refs = dict.fromkeys(REF_PATTERN.findall(sql_path.read_text(encoding="utf-8")))  # unique, in order
    return [(pk, ref, pk) for ref in refs if ref != table for pk in pks.get(ref, ()) if pk in cols]


def _comments(conn, table: str, col: str, doc: str | None) -> list[str]:
    """Column description, plus allowed values / range for lookup and range columns."""
    parts = [doc] if doc else []
    if col in LOOKUP_COLUMNS.get(table, ()):
        vals = [r[0] for r in conn.execute(
            f'SELECT DISTINCT "{col}" FROM {SCHEMA_NAME}."{table}" WHERE "{col}" IS NOT NULL '
            f"ORDER BY 1 LIMIT {MAX_LOOKUP_VALUES + 1}"
        ).fetchall()]
        if len(vals) > MAX_LOOKUP_VALUES:
            logger.warning("%s.%s has >%d distinct values; truncating allowed list.", table, col, MAX_LOOKUP_VALUES)
        if vals:
            parts.append(f"allowed: {vals[:MAX_LOOKUP_VALUES]}")
    if col in RANGE_COLUMNS:
        lo, hi = conn.execute(f'SELECT MIN("{col}"), MAX("{col}") FROM {SCHEMA_NAME}."{table}"').fetchone()
        if lo is not None and hi is not None:
            parts.append(f"range: {lo}..{hi}")
    return parts


def _table_ddl(conn, table: str, cols: list, table_docs: dict, col_docs: dict, pks: tuple, fks: list) -> str:
    """One DAIL-SQL CREATE TABLE block with keys, descriptions and allowed values."""
    entries: list[tuple[str, str]] = []  # (definition, trailing comment)
    for name, dtype, nullable in cols:
        parts = _comments(conn, table, name, col_docs.get((table, name)))
        entries.append((
            f"    {name} {dtype}{'' if nullable == 'YES' else ' NOT NULL'}",
            f" -- {' | '.join(parts)}" if parts else "",
        ))
    if pks:
        entries.append((f"    PRIMARY KEY ({', '.join(pks)})", ""))
    entries += [(f"    FOREIGN KEY ({c}) REFERENCES {SCHEMA_NAME}.{t}({r})", "") for c, t, r in fks]

    lines = [f"-- {table_docs[table]}"] if table in table_docs else []
    lines.append(f"CREATE TABLE {SCHEMA_NAME}.{table} (")
    lines += [f"{d}{',' if i < len(entries) - 1 else ''}{c}" for i, (d, c) in enumerate(entries)]
    return "\n".join(lines + [");"])


def build_schema(output_path: Path | None = None) -> str:
    """Build the DAIL-SQL code-representation schema for the DuckDB `marts` tables, save it, return it."""
    marts_dir = _resolve_marts_dir()
    prompts_dir = Path(getattr(config, "PROMPTS_DIR", config.project_root / "src" / "text_to_sql" / "prompts"))
    target = Path(output_path or prompts_dir / "sec_schema.sql")
    table_docs, col_docs, unique_cols = load_dbt_metadata(marts_dir)

    with closing(duckdb.connect(str(config.DB_FILE_PATH), read_only=True)) as conn:  # raises if file is missing
        tables = [r[0] for r in conn.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = ? AND table_type = 'BASE TABLE'",
            [SCHEMA_NAME],
        ).fetchall()]
        if not tables:
            raise RuntimeError(f"No tables found in DuckDB schema '{SCHEMA_NAME}'. Run dbt first.")
        tables.sort(key=lambda t: (not t.startswith("dim_"), t))  # dims first so PKs appear before FKs

        columns = {
            t: conn.execute(
                "SELECT column_name, data_type, is_nullable FROM information_schema.columns "
                "WHERE table_schema = ? AND table_name = ? ORDER BY ordinal_position",
                [SCHEMA_NAME, t],
            ).fetchall()
            for t in tables
        }
        names = {t: {c[0] for c in columns[t]} for t in tables}
        pks = {t: _primary_keys(t, names[t], unique_cols) for t in tables}  # all PKs known before inferring FKs
        schema_text = "\n\n".join(
            _table_ddl(conn, t, columns[t], table_docs, col_docs, pks[t],
                       infer_foreign_keys(t, names[t], marts_dir, pks))
            for t in tables
        ) + "\n"

    # Atomic write so sec_schema.sql is never half-written
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(schema_text, encoding="utf-8")
    tmp.replace(target)
    logger.info("Saved schema (%d tables, %d chars) to %s", len(tables), len(schema_text), target)
    return schema_text


if __name__ == "__main__":
    print(build_schema())