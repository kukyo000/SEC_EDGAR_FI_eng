import json
import random
import shutil
import zipfile
from collections import defaultdict
from pathlib import Path

import requests
from datasets import load_dataset

from src.config import config
from src.logging_setup import get_logger

# Run via: python -m scripts.setup_spider

logger = get_logger(__name__)

SPIDER_DB_URLS = [
    "https://huggingface.co/datasets/xlangai/spider/resolve/main/spider.zip",
    "https://huggingface.co/datasets/richardr1126/spider-context-validation/resolve/main/database.zip",
]


def _download_file(url: str, dest: Path) -> bool:
    """Stream a remote zip archive to disk."""
    try:
        logger.info("Downloading Spider SQLite databases from %s ...", url)
        with requests.get(url, stream=True, timeout=60) as resp:
            resp.raise_for_status()
            with dest.open("wb") as fh:
                for chunk in resp.iter_content(chunk_size=1024 * 256):
                    if chunk:
                        fh.write(chunk)
        return True
    except Exception as exc:
        logger.warning("Download failed from %s: %s", url, exc)
        return False


def _extract_sqlite_databases(zip_path: Path, spider_dir: Path) -> Path:
    """Extract .sqlite database files into data/spider/database/<db_id>/<db_id>.sqlite."""
    db_root = spider_dir / "database"
    db_root.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(zip_path, "r") as zf:
        for member in zf.namelist():
            if member.endswith(".sqlite"):
                sqlite_name = Path(member).name
                db_id = Path(sqlite_name).stem
                target_dir = db_root / db_id
                target_dir.mkdir(parents=True, exist_ok=True)
                target_file = target_dir / sqlite_name
                with zf.open(member) as src, target_file.open("wb") as dst:
                    shutil.copyfileobj(src, dst)

    extracted = list(db_root.glob("*/*.sqlite"))
    logger.info("Extracted %d SQLite databases into %s", len(extracted), db_root)
    return db_root


def build_spider_files(subset_size: int = 100, seed: int = 42) -> None:
    spider_dir = Path(getattr(config, "SPIDER_DIR", config.project_root / "data" / "spider"))
    spider_dir.mkdir(parents=True, exist_ok=True)

    # 1. Load train & validation question-SQL pairs from Hugging Face
    logger.info("Loading xlangai/spider splits from Hugging Face...")
    ds = load_dataset("xlangai/spider")

    train_items = [
        {
            "id": f"spider_train_{idx:04d}",
            "db_id": row["db_id"],
            "question": row["question"].strip(),
            "sql": row["query"].strip(),
            "difficulty": "spider_train",
        }
        for idx, row in enumerate(ds["train"])
    ]
    (spider_dir / "spider_example_pool.json").write_text(
        json.dumps(train_items, indent=2), encoding="utf-8"
    )
    logger.info("Saved %d Spider train pool items.", len(train_items))

    dev_items = [
        {
            "id": f"spider_dev_{idx:04d}",
            "db_id": row["db_id"],
            "question": row["question"].strip(),
            "sql": row["query"].strip(),
            "difficulty": "spider_dev",
        }
        for idx, row in enumerate(ds["validation"])
    ]
    (spider_dir / "spider_dev_full.json").write_text(
        json.dumps(dev_items, indent=2), encoding="utf-8"
    )

    # 2. Build deterministic stratified subset across all 20 unseen dev databases
    rng = random.Random(seed)
    by_db: dict[str, list[dict]] = defaultdict(list)
    for item in dev_items:
        by_db[item["db_id"]].append(item)

    for db_list in by_db.values():
        rng.shuffle(db_list)

    stratified: list[dict] = []
    db_ids = sorted(by_db.keys())
    idx_cursor = 0
    while len(stratified) < min(subset_size, len(dev_items)):
        added_in_round = False
        for db_id in db_ids:
            if idx_cursor < len(by_db[db_id]) and len(stratified) < subset_size:
                stratified.append(by_db[db_id][idx_cursor])
                added_in_round = True
        if not added_in_round:
            break
        idx_cursor += 1

    (spider_dir / "spider_dev_subset_100.json").write_text(
        json.dumps(stratified, indent=2), encoding="utf-8"
    )
    logger.info(
        "Saved %d stratified Spider dev questions across %d databases.",
        len(stratified),
        len(db_ids),
    )

    # 3. Download and extract SQLite database files if not already present
    db_root = spider_dir / "database"
    if len(list(db_root.glob("*/*.sqlite"))) >= 160:
        logger.info("Spider SQLite databases already exist at %s; skipping download.", db_root)
        return

    tmp_zip = spider_dir / "spider_databases.zip"
    if tmp_zip.is_file():
        _extract_sqlite_databases(tmp_zip, spider_dir)
        tmp_zip.unlink(missing_ok=True)
        return
    for url in SPIDER_DB_URLS:
        if _download_file(url, tmp_zip):
            _extract_sqlite_databases(tmp_zip, spider_dir)
            tmp_zip.unlink(missing_ok=True)
            break
    else:
        raise RuntimeError(
            f"Could not download Spider SQLite archive automatically. "
            f"Download spider.zip manually and extract its `database/` folder into {db_root}."
        )


if __name__ == "__main__":
    build_spider_files()