import sqlite3
from contextlib import closing
from pathlib import Path

from src.config import config


def build_spider_schema(db_id: str, spider_dir: Path | None = None) -> str:
    """Introspect a Spider SQLite database into DAIL-SQL's CREATE TABLE representation (with PKs and FKs)."""
    base = Path(spider_dir or config.project_root / "data" / "spider")
    path = base / "database" / db_id / f"{db_id}.sqlite"
    if not path.is_file():
        raise FileNotFoundError(f"Spider SQLite DB not found: {path}")

    with closing(sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)) as conn:  # strictly read-only
        tables = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )]
        blocks = []
        for table in tables:
            cols = conn.execute(f'PRAGMA table_info("{table}")').fetchall()  # (cid, name, type, notnull, default, pk)
            entries = [
                f"    {name} {(ctype or '').strip() or 'TEXT'}{' NOT NULL' if notnull else ''}"
                for _, name, ctype, notnull, _, _ in cols
            ]
            pks = [c[1] for c in sorted(cols, key=lambda c: c[5]) if c[5] > 0]  # pk is the 1-based key position
            if pks:
                entries.append(f"    PRIMARY KEY ({', '.join(pks)})")
            for _, _, ref_table, from_col, to_col, *_ in conn.execute(f'PRAGMA foreign_key_list("{table}")'):
                entries.append(f"    FOREIGN KEY ({from_col}) REFERENCES {ref_table}({to_col})")
            blocks.append(f"CREATE TABLE {table} (\n" + ",\n".join(entries) + "\n);")
    return "\n\n".join(blocks) + "\n"


if __name__ == "__main__":
    print(build_spider_schema("concert_singer"))