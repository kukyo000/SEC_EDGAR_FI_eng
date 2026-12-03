import sqlite3
from pathlib import Path

from src.config import config


def build_spider_schema(db_id: str, spider_dir: Path | None = None) -> str:
    """
    Introspect a Spider SQLite database and return DAIL-SQL's CREATE TABLE
    code representation with primary and foreign keys.
    """
    base_dir = Path(spider_dir) if spider_dir else config.project_root / "data" / "spider"
    sqlite_path = base_dir / "database" / db_id / f"{db_id}.sqlite"
    if not sqlite_path.is_file():
        raise FileNotFoundError(f"Spider SQLite DB not found: {sqlite_path}")

    # Open strictly read-only via SQLite URI mode
    uri = f"file:{sqlite_path.as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    try:
        tables = [
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name;"
            ).fetchall()
        ]

        ddl_blocks: list[str] = []
        for table in tables:
            cols_info = conn.execute(f'PRAGMA table_info("{table}");').fetchall()
            fk_info = conn.execute(f'PRAGMA foreign_key_list("{table}");').fetchall()

            entries: list[str] = []
            pk_cols: list[str] = []

            for _, col_name, col_type, not_null, _, pk_idx in cols_info:
                dtype = col_type.strip() if col_type and col_type.strip() else "TEXT"
                null_str = " NOT NULL" if not_null else ""
                entries.append(f"    {col_name} {dtype}{null_str}")
                if pk_idx > 0:
                    pk_cols.append((pk_idx, col_name))

            if pk_cols:
                pk_cols.sort(key=lambda x: x[0])
                entries.append(f"    PRIMARY KEY ({', '.join(c for _, c in pk_cols)})")

            for _, _, ref_table, from_col, to_col, *_ in fk_info:
                entries.append(
                    f"    FOREIGN KEY ({from_col}) REFERENCES {ref_table}({to_col})"
                )

            body = ",\n".join(entries)
            ddl_blocks.append(f"CREATE TABLE {table} (\n{body}\n);")

        return "\n\n".join(ddl_blocks) + "\n"
    finally:
        conn.close()


if __name__ == "__main__":
    print(build_spider_schema("concert_singer"))