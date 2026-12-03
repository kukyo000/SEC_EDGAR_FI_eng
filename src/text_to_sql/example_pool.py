import json
import re
from dataclasses import dataclass, field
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
    masked_question: str | None = field(default=None)
    sql_skeleton: str | None = field(default=None)


def _normalize_text(text: str) -> str:
    """Normalize whitespace and casing for leakage comparison."""
    return re.sub(r"\s+", " ", text.strip().lower()).rstrip(";")


def _default_prompts_dir() -> Path:
    return Path(getattr(config, "PROMPTS_DIR", config.project_root / "prompts"))


def _default_spider_dir() -> Path:
    return Path(getattr(config, "SPIDER_DIR", config.project_root / "data" / "spider"))


def load_sec_example_pool(path: Path | None = None) -> list[ExampleItem]:
    """Load the curated SEC (question, sql) retrieval pool from JSON."""
    pool_path = Path(path) if path else _default_prompts_dir() / "sec_example_pool.json"
    if not pool_path.is_file():
        raise FileNotFoundError(f"SEC example pool not found at {pool_path}")

    raw_items = json.loads(pool_path.read_text(encoding="utf-8"))
    items = [
        ExampleItem(
            id=entry["id"],
            question=entry["question"].strip(),
            sql=entry["sql"].strip(),
            domain="sec",
            db_id="sec_edgar",
            category=entry.get("category", "general"),
            difficulty=entry.get("difficulty", "medium"),
        )
        for entry in raw_items
    ]
    logger.info("Loaded %d SEC pool examples from %s", len(items), pool_path)
    return items


def load_sec_eval_questions(path: Path | None = None) -> list[ExampleItem]:
    """Load the held-out SEC evaluation questions from JSON."""
    eval_path = Path(path) if path else _default_prompts_dir() / "sec_eval_questions.json"
    if not eval_path.is_file():
        raise FileNotFoundError(f"SEC evaluation set not found at {eval_path}")

    raw_items = json.loads(eval_path.read_text(encoding="utf-8"))
    items = [
        ExampleItem(
            id=entry["id"],
            question=entry["question"].strip(),
            sql=entry["sql"].strip(),
            domain="sec",
            db_id="sec_edgar",
            category=entry.get("category", "general"),
            difficulty=entry.get("difficulty", "medium"),
        )
        for entry in raw_items
    ]
    logger.info("Loaded %d SEC held-out evaluation questions from %s", len(items), eval_path)
    return items


def load_spider_pool(
    split: Literal["train", "dev_subset"] = "train",
    spider_dir: Path | None = None,
) -> list[ExampleItem]:
    """
    Load Spider 1.0 examples prepared by scripts/setup_spider.py.
    - 'train': 7,000-example retrieval pool
    - 'dev_subset': 100-question stratified evaluation set
    """
    base_dir = Path(spider_dir) if spider_dir else _default_spider_dir()
    filename = (
        "spider_example_pool.json" if split == "train" else "spider_dev_subset_100.json"
    )
    target = base_dir / filename
    if not target.is_file():
        raise FileNotFoundError(
            f"Spider split '{split}' not found at {target}. Run `python -m scripts.setup_spider` first."
        )

    raw_items = json.loads(target.read_text(encoding="utf-8"))
    items = [
        ExampleItem(
            id=entry["id"],
            question=entry["question"].strip(),
            sql=entry["sql"].strip(),
            domain="spider",
            db_id=entry["db_id"],
            category=entry["db_id"],
            difficulty=entry.get("difficulty", "spider"),
        )
        for entry in raw_items
    ]
    logger.info("Loaded %d Spider '%s' examples from %s", len(items), split, target)
    return items


def check_no_leakage(
    pool: list[ExampleItem], eval_set: list[ExampleItem]
) -> None:
    """Ensure zero question or SQL overlap between the retrieval pool and evaluation set."""
    pool_questions = {_normalize_text(x.question) for x in pool}
    pool_sqls = {_normalize_text(x.sql) for x in pool}

    leaked_q = [x.id for x in eval_set if _normalize_text(x.question) in pool_questions]
    leaked_sql = [x.id for x in eval_set if _normalize_text(x.sql) in pool_sqls]

    if leaked_q or leaked_sql:
        raise ValueError(
            f"Data leakage detected! Overlapping questions={leaked_q}, overlapping SQL={leaked_sql}"
        )
    logger.info(
        "Leakage check passed: 0 overlaps between %d pool items and %d eval items.",
        len(pool),
        len(eval_set),
    )


def validate_sec_queries(items: list[ExampleItem]) -> dict[str, int]:
    """
    Execute every SEC query read-only against DuckDB to verify syntax and schema alignment.
    Returns mapping of item_id -> row_count.
    """
    db_path = Path(config.DB_FILE_PATH)
    if not db_path.is_file():
        raise FileNotFoundError(f"DuckDB database not found at {db_path}")

    row_counts: dict[str, int] = {}
    failures: list[tuple[str, str]] = []

    conn = duckdb.connect(str(db_path), read_only=True)
    try:
        for item in items:
            sql_upper = item.sql.lstrip().upper()
            if not (sql_upper.startswith("SELECT") or sql_upper.startswith("WITH")):
                failures.append((item.id, "Query is not read-only SELECT/WITH"))
                continue
            try:
                rows = conn.execute(item.sql).fetchall()
                row_counts[item.id] = len(rows)
            except Exception as exc:
                failures.append((item.id, str(exc)))
    finally:
        conn.close()

    if failures:
        for item_id, err in failures:
            logger.error("Query validation failed for %s: %s", item_id, err)
        raise RuntimeError(f"{len(failures)}/{len(items)} SEC queries failed DuckDB validation.")

    empty_ids = [k for k, v in row_counts.items() if v == 0]
    if empty_ids:
        logger.warning(
            "%d queries returned 0 rows (verify expected for edge cases): %s",
            len(empty_ids),
            empty_ids,
        )

    logger.info("Validated %d/%d SEC queries cleanly on DuckDB.", len(items), len(items))
    return row_counts


if __name__ == "__main__":
    pool_items = load_sec_example_pool()
    eval_items = load_sec_eval_questions()
    check_no_leakage(pool_items, eval_items)
    counts = validate_sec_queries(pool_items + eval_items)
    print(f"Success! Verified {len(pool_items)} pool + {len(eval_items)} eval queries.")
    print(f"Non-empty queries: {sum(1 for c in counts.values() if c > 0)}/{len(counts)}")