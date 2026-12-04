import json
import random
import shutil
import urllib.request
import zipfile
from itertools import zip_longest
from pathlib import Path

from datasets import load_dataset

from src.config import config
from src.logging_setup import get_logger

# Run via: python -m scripts.setup_spider

logger = get_logger(__name__)

SPIDER_DB_URLS = [
    "https://huggingface.co/datasets/xlangai/spider/resolve/main/spider.zip",
    "https://huggingface.co/datasets/richardr1126/spider-context-validation/resolve/main/database.zip",
]


def _items(split, label: str) -> list[dict]:
    return [
        {
            "id": f"spider_{label}_{i:04d}",
            "db_id": row["db_id"],
            "question": row["question"].strip(),
            "sql": row["query"].strip(),
            "difficulty": f"spider_{label}",
        }
        for i, row in enumerate(split)
    ]


def _save(path: Path, items: list[dict]) -> None:
    path.write_text(json.dumps(items, indent=2), encoding="utf-8")


def _download_and_extract(db_root: Path, tmp_zip: Path) -> None:
    """Fetch the Spider zip (unless already on disk) and unpack each *.sqlite to database/<db_id>/."""
    if not tmp_zip.is_file():
        for url in SPIDER_DB_URLS:
            try:
                logger.info("Downloading Spider SQLite databases from %s ...", url)
                with urllib.request.urlopen(url, timeout=60) as resp, tmp_zip.open("wb") as fh:
                    shutil.copyfileobj(resp, fh)
                break
            except Exception as exc:
                logger.warning("Download failed from %s: %s", url, exc)
                tmp_zip.unlink(missing_ok=True)  # don't keep a partial file
        else:
            raise RuntimeError(
                f"Could not download Spider SQLite archive automatically. "
                f"Download spider.zip manually and extract its `database/` folder into {db_root}."
            )

    with zipfile.ZipFile(tmp_zip) as zf:
        for member in zf.namelist():
            if member.endswith(".sqlite"):
                name = Path(member).name
                target = db_root / Path(name).stem / name
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(member) as src, target.open("wb") as dst:
                    shutil.copyfileobj(src, dst)
    tmp_zip.unlink()
    logger.info("Extracted %d SQLite databases into %s", len(list(db_root.glob("*/*.sqlite"))), db_root)


def build_spider_files(subset_size: int = 100, seed: int = 42) -> None:
    spider_dir = Path(getattr(config, "SPIDER_DIR", config.project_root / "data" / "spider"))
    spider_dir.mkdir(parents=True, exist_ok=True)

    # 1. Question-SQL pairs from Hugging Face
    logger.info("Loading xlangai/spider splits from Hugging Face...")
    ds = load_dataset("xlangai/spider")
    train, dev = _items(ds["train"], "train"), _items(ds["validation"], "dev")
    _save(spider_dir / "spider_example_pool.json", train)
    _save(spider_dir / "spider_dev_full.json", dev)

    # 2. Deterministic dev subset, round-robin across databases so every db is represented
    rng = random.Random(seed)
    by_db: dict[str, list[dict]] = {}
    for item in dev:
        by_db.setdefault(item["db_id"], []).append(item)
    for items in by_db.values():
        rng.shuffle(items)
    rounds = zip_longest(*(by_db[db] for db in sorted(by_db)))
    subset = [x for rnd in rounds for x in rnd if x is not None][:subset_size]
    _save(spider_dir / "spider_dev_subset_100.json", subset)
    logger.info("Saved %d train, %d dev, %d subset questions.", len(train), len(dev), len(subset))

    # 3. SQLite databases (skipped if already present)
    db_root = spider_dir / "database"
    if len(list(db_root.glob("*/*.sqlite"))) >= 160:
        logger.info("Spider SQLite databases already exist at %s; skipping download.", db_root)
        return
    _download_and_extract(db_root, spider_dir / "spider_databases.zip")


if __name__ == "__main__":
    build_spider_files()