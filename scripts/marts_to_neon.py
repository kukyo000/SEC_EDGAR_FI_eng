import math

import duckdb
from psycopg2.extras import execute_values

from src.config import config
from src.db_conn import get_conn
from src.logging_setup import get_logger

# Run via: python -m scripts.marts_to_neon

logger = get_logger(__name__)

PRIMARY_KEYS = {
    "dim_company": ("cik",),
    "dim_metric": ("metric_name",),
    "fct_balance_sheet": ("cik", "fiscal_year"),
    "fct_cash_flow": ("cik", "fiscal_year"),
    "fct_data_coverage": ("cik", "fiscal_year"),
    "fct_financial_ratios": ("cik", "fiscal_year"),
    "fct_income_statement": ("cik", "fiscal_year"),
}
# shortcut: only DuckDB types that Postgres spells differently; add more if a new mart column type fails
PG_TYPES = {"DOUBLE": "DOUBLE PRECISION", "FLOAT": "REAL", "TINYINT": "SMALLINT"}


def clean(row):
    """NaN/Inf -> NULL."""
    return tuple(None if isinstance(v, float) and not math.isfinite(v) else v for v in row)


def main():
    duck = duckdb.connect(str(config.DB_FILE_PATH), read_only=True)
    tables = [r[0] for r in duck.execute(
        "SELECT table_name FROM information_schema.tables "
        "WHERE table_schema = 'marts' AND table_type = 'BASE TABLE'"
    ).fetchall()]
    tables.sort(key=lambda t: (not t.startswith("dim_"), t))  # dims first so FKs resolve

    pg = get_conn()
    with pg, pg.cursor() as cur:  # `with pg` = one transaction: commit on success, rollback on error
        cur.execute("CREATE SCHEMA IF NOT EXISTS marts")
        for t in tables:
            cols = duck.execute(
                "SELECT column_name, data_type, is_nullable FROM information_schema.columns "
                "WHERE table_schema = 'marts' AND table_name = ? ORDER BY ordinal_position", [t]
            ).fetchall()
            defs = [f'"{n}" {PG_TYPES.get(ty, ty)}' + ("" if nul == "YES" else " NOT NULL") for n, ty, nul in cols]
            if t in PRIMARY_KEYS:
                defs.append(f"PRIMARY KEY ({', '.join(PRIMARY_KEYS[t])})")
            if t.startswith("fct_"):
                defs.append('FOREIGN KEY (cik) REFERENCES marts.dim_company(cik)')

            cur.execute(f'DROP TABLE IF EXISTS marts."{t}" CASCADE')
            cur.execute(f'CREATE TABLE marts."{t}" ({", ".join(defs)})')
            rows = [clean(r) for r in duck.execute(f'SELECT * FROM marts."{t}"').fetchall()]
            execute_values(cur, f'INSERT INTO marts."{t}" VALUES %s', rows, page_size=500)
            logger.info("Loaded marts.%s (%d rows)", t, len(rows))


if __name__ == "__main__":
    main()