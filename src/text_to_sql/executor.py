import datetime
import decimal
import hashlib
import json
import math
import re
import sqlite3
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import duckdb

from src.config import config
from src.db_conn import get_conn
from src.logging_setup import get_logger

# Run verification via: python -m src.text_to_sql.executor

logger = get_logger(__name__)

DomainType = Literal["sec", "spider"]

CACHE_TTL_HOURS = 24
CACHE_SCHEMA = "cache"
SQLITE_MAX_VM_STEPS = 5_000_000  # Guard against runaway Cartesian joins in generated SQL

# Comments and quoted strings in ONE pass, so '--' inside a string is not mistaken for a comment
_NOISE_RE = re.compile(r"/\*.*?\*/|--[^\n]*|'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"", re.DOTALL)
_FORBIDDEN_RE = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|TRUNCATE|REPLACE|MERGE|UPSERT|ATTACH|DETACH|COPY|"
    r"EXPORT|IMPORT|PRAGMA|VACUUM|INSTALL|LOAD|SET|CALL|GRANT|REVOKE|EXEC|EXECUTE)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ExecutionResult:
    """Structured output from executing a read-only SQL query."""

    success: bool
    sql: str
    domain: DomainType
    db_id: str
    columns: list[str] = field(default_factory=list)
    rows: list[list[Any]] = field(default_factory=list)
    row_count: int = 0
    execution_ms: float = 0.0
    from_cache: bool = False
    error: str | None = None


@dataclass(frozen=True)
class CachedSQLResponse:
    """Cached LLM-generated SQL entry retrieved for a repeated question."""

    sql: str
    example_ids: list[str]


def validate_read_only_sql(sql: str) -> str:
    """Ensure SQL is a single read-only SELECT/WITH. Returns normalized SQL or raises ValueError."""
    body = _NOISE_RE.sub(" ", sql or "").strip().rstrip(";")
    if not body:
        raise ValueError("SQL query is empty.")
    if ";" in body:
        raise ValueError("Multiple SQL statements are not allowed in read-only mode.")
    if not re.match(r"\s*(SELECT|WITH)\b", body, re.IGNORECASE):
        raise ValueError("Only read-only SELECT or WITH queries are allowed.")
    hits = {m.upper() for m in _FORBIDDEN_RE.findall(body)}
    if hits:
        raise ValueError(f"Forbidden SQL keyword(s) detected in read-only mode: {sorted(hits)}")
    return sql.strip().rstrip(";") + ";"


def _sha(*parts: str) -> str:
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


def compute_sql_cache_key(domain: str, db_id: str, sql: str) -> str:
    """Deterministic key for a normalized (domain, db_id, SQL) query."""
    return _sha(domain.lower(), db_id, re.sub(r"\s+", " ", sql.strip()).rstrip(";"))


def compute_question_cache_key(domain: str, db_id: str, mode: str, model: str, question: str) -> str:
    """Deterministic key for caching generated SQL per question/mode."""
    return _sha(domain.lower(), db_id, mode.lower(), model, re.sub(r"\s+", " ", question.strip().lower()))


def _cell(val: Any) -> Any:
    """Make DuckDB/SQLite values JSON-serializable (NaN/Inf -> None)."""
    if isinstance(val, decimal.Decimal):
        val = float(val)
    if isinstance(val, float):
        return val if math.isfinite(val) else None
    if isinstance(val, (datetime.date, datetime.datetime)):
        return val.isoformat()
    if isinstance(val, bytes):
        return val.decode("utf-8", errors="replace")
    return val if val is None or isinstance(val, (bool, int, str)) else str(val)


def _fetch(cursor) -> tuple[list[str], list[list[Any]]]:
    cols = [d[0] for d in (cursor.description or [])]
    return cols, [[_cell(c) for c in row] for row in cursor.fetchall()]


class NeonQueryCache:
    """
    NeonDB (PostgreSQL) cache: SQL-hash -> result rows, and question -> generated SQL
    (so repeated questions skip Groq calls). Fails open: if Neon is unreachable, runs uncached.
    """

    def __init__(
        self, ttl_hours: int = CACHE_TTL_HOURS, schema: str = CACHE_SCHEMA, enabled: bool = True
    ) -> None:
        self.ttl_hours = ttl_hours
        self.schema = schema
        self.enabled = enabled and bool(str(config.db_host).strip())
        if not self.enabled:
            logger.info("NeonQueryCache disabled (DB_HOST not configured).")
            return
        try:
            self._run(
                f"""
                CREATE SCHEMA IF NOT EXISTS {schema};
                CREATE TABLE IF NOT EXISTS {schema}.text_to_sql_result_cache (
                    cache_key VARCHAR(64) PRIMARY KEY,
                    domain VARCHAR(16) NOT NULL,
                    db_id VARCHAR(128) NOT NULL,
                    sql_text TEXT NOT NULL,
                    columns_json JSONB NOT NULL,
                    rows_json JSONB NOT NULL,
                    row_count INTEGER NOT NULL,
                    cached_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                CREATE TABLE IF NOT EXISTS {schema}.text_to_sql_prompt_cache (
                    question_key VARCHAR(64) PRIMARY KEY,
                    domain VARCHAR(16) NOT NULL,
                    db_id VARCHAR(128) NOT NULL,
                    mode VARCHAR(32) NOT NULL,
                    model VARCHAR(64) NOT NULL,
                    question_text TEXT NOT NULL,
                    generated_sql TEXT NOT NULL,
                    example_ids_json JSONB NOT NULL,
                    cached_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                """,
                reraise=True,
            )
        except Exception as exc:
            logger.warning("NeonDB cache unavailable during init (%s); running uncached.", exc)
            self.enabled = False

    def _run(self, sql: str, params: tuple = (), fetch: bool = False, reraise: bool = False):
        """One cache DB call: own connection, commit on success, close always. Cache errors never break queries."""
        if not self.enabled:
            return None
        conn = None
        try:
            conn = get_conn()
            with conn, conn.cursor() as cur:
                cur.execute(sql, params)
                return cur.fetchone() if fetch else None
        except Exception as exc:
            if reraise:
                raise
            logger.warning("NeonDB cache operation failed (%s).", exc)
            return None
        finally:
            if conn:
                conn.close()

    def get_result(self, cache_key: str) -> tuple[list[str], list[list[Any]]] | None:
        """Return (columns, rows) if a fresh (< ttl_hours) entry exists."""
        row = self._run(
            f"SELECT columns_json, rows_json FROM {self.schema}.text_to_sql_result_cache "
            "WHERE cache_key = %s AND cached_at >= NOW() - (%s * INTERVAL '1 hour')",
            (cache_key, self.ttl_hours),
            fetch=True,
        )
        return (list(row[0]), list(row[1])) if row else None

    def put_result(self, cache_key, domain, db_id, sql_text, columns, rows) -> None:
        self._run(
            f"""
            INSERT INTO {self.schema}.text_to_sql_result_cache
                (cache_key, domain, db_id, sql_text, columns_json, rows_json, row_count, cached_at)
            VALUES (%s, %s, %s, %s, %s::jsonb, %s::jsonb, %s, NOW())
            ON CONFLICT (cache_key) DO UPDATE SET
                sql_text = EXCLUDED.sql_text, columns_json = EXCLUDED.columns_json,
                rows_json = EXCLUDED.rows_json, row_count = EXCLUDED.row_count, cached_at = NOW()
            """,
            (cache_key, domain, db_id, sql_text, json.dumps(columns), json.dumps(rows), len(rows)),
        )

    def get_generated_sql(self, question_key: str) -> CachedSQLResponse | None:
        """Return cached LLM-generated SQL for a repeated question if within TTL."""
        row = self._run(
            f"SELECT generated_sql, example_ids_json FROM {self.schema}.text_to_sql_prompt_cache "
            "WHERE question_key = %s AND cached_at >= NOW() - (%s * INTERVAL '1 hour')",
            (question_key, self.ttl_hours),
            fetch=True,
        )
        return CachedSQLResponse(sql=str(row[0]), example_ids=list(row[1])) if row else None

    def put_generated_sql(
        self, question_key, domain, db_id, mode, model, question_text, generated_sql, example_ids
    ) -> None:
        self._run(
            f"""
            INSERT INTO {self.schema}.text_to_sql_prompt_cache
                (question_key, domain, db_id, mode, model, question_text, generated_sql, example_ids_json, cached_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, NOW())
            ON CONFLICT (question_key) DO UPDATE SET
                generated_sql = EXCLUDED.generated_sql, example_ids_json = EXCLUDED.example_ids_json,
                cached_at = NOW()
            """,
            (question_key, domain, db_id, mode, model, question_text, generated_sql, json.dumps(example_ids)),
        )


class SQLExecutor:
    """Read-only SQL executor for DuckDB (SEC marts) and SQLite (Spider), with NeonDB result cache."""

    def __init__(
        self,
        duckdb_path: Path | None = None,
        spider_dir: Path | None = None,
        cache: NeonQueryCache | None = None,
        use_cache: bool = True,
    ) -> None:
        self.duckdb_path = Path(duckdb_path or config.DB_FILE_PATH)
        self.spider_dir = Path(
            spider_dir or getattr(config, "SPIDER_DIR", config.project_root / "data" / "spider")
        )
        self.cache = cache if cache is not None else NeonQueryCache(enabled=use_cache)

    def _run_duckdb(self, sql: str) -> tuple[list[str], list[list[Any]]]:
        conn = duckdb.connect(str(self.duckdb_path), read_only=True)  # raises if the file is missing
        try:
            return _fetch(conn.execute(sql))
        finally:
            conn.close()

    def _run_sqlite(self, sql: str, db_id: str) -> tuple[list[str], list[list[Any]]]:
        path = self.spider_dir / "database" / db_id / f"{db_id}.sqlite"
        if not path.is_file():
            raise FileNotFoundError(f"Spider SQLite database not found at {path}")
        conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=15.0)
        try:
            calls = 0

            def guard() -> int:  # nonzero aborts the query
                nonlocal calls
                calls += 1
                return calls * 10_000 > SQLITE_MAX_VM_STEPS

            conn.set_progress_handler(guard, 10_000)
            return _fetch(conn.execute(sql))
        finally:
            conn.close()

    def execute(
        self, sql: str, domain: DomainType = "sec", db_id: str = "sec_edgar", bypass_cache: bool = False
    ) -> ExecutionResult:
        """Validate read-only, then serve from cache or run on DuckDB/SQLite and cache the result."""
        t0 = time.perf_counter()
        ms = lambda: round((time.perf_counter() - t0) * 1000.0, 2)  # noqa: E731

        try:
            safe_sql = validate_read_only_sql(sql)
        except ValueError as exc:
            logger.warning("Blocked unsafe/invalid SQL (%s): %s", exc, sql[:120])
            return ExecutionResult(False, sql, domain, db_id, execution_ms=ms(), error=str(exc))

        key = compute_sql_cache_key(domain, db_id, safe_sql)
        hit = None if bypass_cache else self.cache.get_result(key)
        try:
            if hit is not None:
                cols, rows = hit
            else:
                if domain == "sec":
                    cols, rows = self._run_duckdb(safe_sql)
                elif domain == "spider":
                    cols, rows = self._run_sqlite(safe_sql, db_id)
                else:
                    raise ValueError(f"Unsupported execution domain: {domain!r}")
                self.cache.put_result(key, domain, db_id, safe_sql, cols, rows)
        except Exception as exc:
            logger.warning("SQL execution error [%s | db=%s]: %s", domain, db_id, exc)
            return ExecutionResult(False, safe_sql, domain, db_id, execution_ms=ms(), error=str(exc))

        logger.info("[%s | db=%s] %d rows in %.1f ms (cache_hit=%s)", domain, db_id, len(rows), ms(), hit is not None)
        return ExecutionResult(True, safe_sql, domain, db_id, cols, rows, len(rows), ms(), hit is not None)


def _normalize_row(row: list[Any], float_decimals: int = 2) -> tuple[Any, ...]:
    """Normalize cells so 100 and 100.0 compare equal, with rounding tolerance."""
    return tuple(
        round(float(v), float_decimals) if isinstance(v, (int, float)) and not isinstance(v, bool)
        else v if v is None or isinstance(v, bool)
        else str(v).strip()
        for v in row
    )


def results_match(
    pred: ExecutionResult, gold: ExecutionResult, order_matters: bool | None = None, float_decimals: int = 2
) -> bool:
    """Execution Accuracy (EX) comparator: ignores column aliases, respects ORDER BY when gold has one."""
    if not (pred.success and gold.success) or pred.row_count != gold.row_count:
        return False
    if pred.row_count == 0:
        return True
    if len(pred.columns) != len(gold.columns):
        return False
    if order_matters is None:
        order_matters = bool(re.search(r"\bORDER\s+BY\b", gold.sql, re.IGNORECASE))
    p = [_normalize_row(r, float_decimals) for r in pred.rows]
    g = [_normalize_row(r, float_decimals) for r in gold.rows]
    return p == g if order_matters else Counter(p) == Counter(g)


if __name__ == "__main__":
    from src.text_to_sql.example_pool import load_sec_eval_questions, load_spider_pool

    executor = SQLExecutor()

    for unsafe in (
        "DROP TABLE marts.dim_company;",
        "SELECT 1; DELETE FROM marts.dim_company;",
        "INSERT INTO marts.dim_company (cik) VALUES (1);",
    ):
        assert not executor.execute(unsafe).success, f"Expected block: {unsafe}"

    sec_q = load_sec_eval_questions()[0]
    r1 = executor.execute(sec_q.sql, domain="sec")
    r2 = executor.execute(sec_q.sql, domain="sec")  # second run should be a cache hit
    assert r1.success, r1.error
    assert r2.success and results_match(r1, r2)
    print(f"SEC: {r1.row_count} rows, run1 cached={r1.from_cache}, run2 cached={r2.from_cache}")

    sp_q = load_spider_pool("dev_subset")[0]
    sp = executor.execute(sp_q.sql, domain="spider", db_id=sp_q.db_id)
    assert sp.success, sp.error
    print(f"Spider [{sp_q.db_id}]: {sp.row_count} rows")