import json
import re
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import duckdb

from src.config import config
from src.logging_setup import get_logger

# Run validation via: python -m src.text_to_sql.example_pool

logger = get_logger(__name__)

DomainType = Literal["sec", "spider"]


@dataclass
class ExampleItem:
    """Single (question, sql) demonstration used by DAIL-SQL's selector and organizer."""

    id: str
    question: str
    sql: str
    domain: DomainType = "sec"
    db_id: str = "sec_edgar"
    category: str = "general"
    difficulty: str = "medium"
    masked_question: str | None = None
    sql_skeleton: str | None = None


def _normalize_text(text: str) -> str:
    """Normalize whitespace and casing for leakage comparison."""
    return re.sub(r"\s+", " ", text.strip().lower()).rstrip(";")


def _load(path: Path, domain: DomainType) -> list[ExampleItem]:
    """Read a JSON list of {id, question, sql, ...} entries into ExampleItems."""
    spider = domain == "spider"
    items = [
        ExampleItem(
            id=e["id"],
            question=e["question"].strip(),
            sql=e["sql"].strip(),
            domain=domain,
            db_id=e["db_id"] if spider else "sec_edgar",
            category=e["db_id"] if spider else e.get("category", "general"),
            difficulty=e.get("difficulty", "spider" if spider else "medium"),
        )
        for e in json.loads(path.read_text(encoding="utf-8"))
    ]
    logger.info("Loaded %d %s examples from %s", len(items), domain, path)
    return items


def _prompts_dir() -> Path:
    return Path(getattr(config, "PROMPTS_DIR", config.project_root / "prompts"))


def load_sec_example_pool(path: Path | None = None) -> list[ExampleItem]:
    """Load the curated SEC (question, sql) retrieval pool."""
    return _load(Path(path or _prompts_dir() / "sec_example_pool.json"), "sec")


def load_sec_eval_questions(path: Path | None = None) -> list[ExampleItem]:
    """Load the held-out SEC evaluation questions."""
    return _load(Path(path or _prompts_dir() / "sec_eval_questions.json"), "sec")


def load_spider_pool(
    split: Literal["train", "dev_subset"] = "train", spider_dir: Path | None = None
) -> list[ExampleItem]:
    """Load Spider examples written by scripts/setup_spider.py ('train' pool or 'dev_subset' eval set)."""
    base = Path(spider_dir or getattr(config, "SPIDER_DIR", config.project_root / "data" / "spider"))
    name = "spider_example_pool.json" if split == "train" else "spider_dev_subset_100.json"
    return _load(base / name, "spider")  # missing file? run `python -m scripts.setup_spider`


def check_no_leakage(pool: list[ExampleItem], eval_set: list[ExampleItem]) -> None:
    """Ensure zero question or SQL overlap between the retrieval pool and evaluation set."""
    pool_q = {_normalize_text(x.question) for x in pool}
    pool_sql = {_normalize_text(x.sql) for x in pool}
    leaked_q = [x.id for x in eval_set if _normalize_text(x.question) in pool_q]
    leaked_sql = [x.id for x in eval_set if _normalize_text(x.sql) in pool_sql]
    if leaked_q or leaked_sql:
        raise ValueError(f"Data leakage detected! Overlapping questions={leaked_q}, overlapping SQL={leaked_sql}")
    logger.info("Leakage check passed: %d pool items vs %d eval items.", len(pool), len(eval_set))


def validate_sec_queries(items: list[ExampleItem]) -> dict[str, int]:
    """Run every SEC query read-only on DuckDB to check syntax and schema. Returns item_id -> row_count."""
    row_counts: dict[str, int] = {}
    failures: list[str] = []
    with closing(duckdb.connect(str(config.DB_FILE_PATH), read_only=True)) as conn:  # read-only: writes can't run
        for item in items:
            try:
                row_counts[item.id] = len(conn.execute(item.sql).fetchall())
            except Exception as exc:
                logger.error("Query validation failed for %s: %s", item.id, exc)
                failures.append(item.id)
    if failures:
        raise RuntimeError(f"{len(failures)}/{len(items)} SEC queries failed DuckDB validation.")

    empty = [k for k, v in row_counts.items() if v == 0]
    if empty:
        logger.warning("%d queries returned 0 rows (verify expected for edge cases): %s", len(empty), empty)
    logger.info("Validated %d SEC queries cleanly on DuckDB.", len(items))
    return row_counts


if __name__ == "__main__":
    pool_items = load_sec_example_pool()
    eval_items = load_sec_eval_questions()
    check_no_leakage(pool_items, eval_items)
    counts = validate_sec_queries(pool_items + eval_items)
    print(f"Success! Verified {len(pool_items)} pool + {len(eval_items)} eval queries.")
    print(f"Non-empty queries: {sum(1 for c in counts.values() if c > 0)}/{len(counts)}")