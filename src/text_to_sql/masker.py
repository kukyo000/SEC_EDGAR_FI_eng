import re
import sqlite3
from pathlib import Path

import duckdb

from src.config import config
from src.logging_setup import get_logger
from src.text_to_sql.example_pool import (
    ExampleItem,
    load_sec_eval_questions,
    load_sec_example_pool,
    load_spider_pool,
)

# Run verification via: python -m src.text_to_sql.masker

logger = get_logger(__name__)

# Natural-language aliases mapped alongside exact dim_metric column names
SEC_METRIC_PHRASES: tuple[str, ...] = (
    # Exact dim_metric names (snake_case & space-separated)
    "capital_expenditures",
    "capital expenditures",
    "capex",
    "cash_and_equivalents",
    "cash and cash equivalents",
    "cash and equivalents",
    "cost_of_revenue",
    "cost of revenue",
    "current_ratio",
    "current ratio",
    "debt_to_equity",
    "debt-to-equity",
    "debt to equity",
    "depreciation_amortization",
    "depreciation and amortization",
    "depreciation amortization",
    "d&a",
    "diluted_shares",
    "diluted shares",
    "dividends_paid",
    "dividends paid",
    "effective_tax_rate_pct",
    "effective tax rate percentage",
    "effective tax rate",
    "eps_basic",
    "basic eps",
    "basic earnings per share",
    "eps_diluted",
    "diluted eps",
    "diluted earnings per share",
    "eps",
    "financing_cash_flow",
    "financing cash flow",
    "free_cash_flow_margin_pct",
    "free cash flow margin percentage",
    "free cash flow margin",
    "free_cash_flow",
    "free cash flow",
    "fcf",
    "gross_margin_pct",
    "gross margin percentage",
    "gross margin",
    "gross_profit",
    "gross profit",
    "income_before_tax",
    "income before tax",
    "pre-tax income",
    "pretax income",
    "income_tax_expense",
    "income tax expense",
    "interest_expense",
    "interest expense",
    "investing_cash_flow",
    "investing cash flow",
    "long_term_debt",
    "long-term debt",
    "long term debt",
    "net_income_growth_yoy_pct",
    "net income growth year-over-year",
    "net income growth yoy",
    "net income growth",
    "net_income",
    "net income",
    "net_margin_pct",
    "net margin percentage",
    "net margin",
    "operating_cash_flow",
    "operating cash flow",
    "ocf",
    "operating_expenses",
    "operating expenses",
    "opex",
    "operating_income",
    "operating income",
    "operating_margin_pct",
    "operating margin percentage",
    "operating margin",
    "rd_intensity_pct",
    "r&d intensity percentage",
    "r&d intensity",
    "research_and_development",
    "research and development",
    "r&d",
    "return_on_assets_pct",
    "return on assets",
    "roa",
    "return_on_equity_pct",
    "return on equity",
    "roe",
    "revenue_growth_yoy_pct",
    "revenue growth year-over-year",
    "revenue growth yoy",
    "revenue growth",
    "revenue",
    "selling_general_admin",
    "selling, general and administrative",
    "selling general admin",
    "sg&a",
    "share_repurchases",
    "share repurchases",
    "buybacks",
    "stockholders_equity",
    "stockholders' equity",
    "stockholders equity",
    "shareholders' equity",
    "shareholders equity",
    "total_assets",
    "total assets",
    "total_current_assets",
    "total current assets",
    "current assets",
    "total_current_liabilities",
    "total current liabilities",
    "current liabilities",
    "total_liabilities_and_equity",
    "total liabilities and equity",
    "total_liabilities",
    "total liabilities",
    # Derived / analyst composite phrases in pool & eval questions
    "working capital",
    "net debt",
    "ebitda",
    "interest coverage ratio",
    "interest coverage",
    "asset turnover",
    "equity multiplier",
    "data coverage percentage",
    "data coverage",
    "coverage_pct",
    "missing_metrics",
    "missing metrics",
    "has_derived_values",
    "derived values",
    "has_restated_values",
    "restated values",
    "restated figures",
)

FALLBACK_COMPANY_NAMES: tuple[str, ...] = (
    "Alphabet",
    "Amazon",
    "Apple",
    "Bank of America",
    "Chevron",
    "Costco",
    "Intel",
    "JPMorgan Chase",
    "JPMorgan",
    "Johnson & Johnson",
    "Meta Platforms",
    "Meta",
    "Microsoft",
    "NVIDIA",
    "Oracle",
    "Pfizer",
    "Procter & Gamble",
    "Tesla",
    "UnitedHealth Group",
    "UnitedHealth",
    "Visa",
    "Walmart",
)

FALLBACK_SECTORS: tuple[str, ...] = (
    "Communication Services",
    "Consumer Discretionary",
    "Consumer Staples",
    "Energy",
    "Financials",
    "Health Care",
    "Information Technology",
)

SEC_TABLE_PHRASES: tuple[str, ...] = (
    "dim_company",
    "dim_metric",
    "fct_balance_sheet",
    "fct_cash_flow",
    "fct_data_coverage",
    "fct_financial_ratios",
    "fct_income_statement",
    "income statement",
    "balance sheet",
    "cash flow",
)

# Precompiled generic patterns
_QUOTED_STR_RE = re.compile(r"'[^']*'|\"[^\"]*\"")
_YEAR_RE = re.compile(r"\b(?:19|20)\d{2}\b")
_CURRENCY_NUM_RE = re.compile(
    r"\$\s*\d+(?:,\d{3})*(?:\.\d+)?(?:\s*(?:billion|million|thousand|bn|mn|b|m|k))?\b",
    re.IGNORECASE,
)
_PERCENT_NUM_RE = re.compile(r"\b\d+(?:\.\d+)?\s*(?:%|percent|percentage points|pts)\b", re.IGNORECASE)
_PLAIN_NUM_RE = re.compile(r"\b\d+(?:,\d{3})*(?:\.\d+)?\b")
_POSSESSIVE_CLEAN_RE = re.compile(r"(\[(?:COMPANY|TABLE|COLUMN)\])(?:'s|’s)\b")
_WHITESPACE_RE = re.compile(r"\s+")


def _build_phrase_regex(phrases: set[str], ignore_case: bool = True) -> re.Pattern[str]:
    """Compile a longest-first alternation regex with word-like boundaries."""
    cleaned = sorted({p.strip() for p in phrases if p and p.strip()}, key=len, reverse=True)
    if not cleaned:
        return re.compile(r"(?!)")  # Never matches
    escaped = [re.escape(p) for p in cleaned]
    # Use lookarounds so symbols like '&' or '%' inside phrases match cleanly
    pattern = r"(?<![A-Za-z0-9_])(?:" + "|".join(escaped) + r")(?![A-Za-z0-9_])"
    flags = re.IGNORECASE if ignore_case else 0
    return re.compile(pattern, flags)


class QuestionMasker:
    """
    Replaces domain-specific entities, schema names, and literal values in natural-language
    questions with standardized placeholders for DAIL-SQL structural retrieval.
    """

    def __init__(self, spider_dir: Path | None = None) -> None:
        self.spider_dir = (
            Path(spider_dir)
            if spider_dir
            else Path(getattr(config, "SPIDER_DIR", config.project_root / "data" / "spider"))
        )
        self._spider_cache: dict[str, tuple[re.Pattern[str], re.Pattern[str]]] = {}
        self._init_sec_patterns()

    def _init_sec_patterns(self) -> None:
        """Load SEC vocabulary from DuckDB marts if available, merged with static aliases."""
        tickers = set(getattr(config, "company_ticker_dict", {}).keys())
        company_names = set(FALLBACK_COMPANY_NAMES)
        sectors = set(FALLBACK_SECTORS)
        metrics = set(SEC_METRIC_PHRASES)
        tables = set(SEC_TABLE_PHRASES)

        db_path = Path(config.DB_FILE_PATH)
        if db_path.is_file():
            conn = duckdb.connect(str(db_path), read_only=True)
            try:
                comp_rows = conn.execute(
                    "SELECT ticker, company_name, sector FROM marts.dim_company"
                ).fetchall()
                for ticker, cname, sector in comp_rows:
                    if ticker:
                        tickers.add(str(ticker).strip())
                    if cname:
                        company_names.add(str(cname).strip())
                    if sector:
                        sectors.add(str(sector).strip())

                metric_rows = conn.execute(
                    "SELECT metric_name, mart_table FROM marts.dim_metric"
                ).fetchall()
                for mname, mtable in metric_rows:
                    if mname:
                        m_str = str(mname).strip()
                        metrics.add(m_str)
                        metrics.add(m_str.replace("_", " "))
                    if mtable:
                        tables.add(str(mtable).strip())
            except Exception as exc:
                logger.warning("Could not read live SEC vocab from DuckDB (%s); using fallback.", exc)
            finally:
                conn.close()

        # Order matters: metrics/tables before case-sensitive tickers so 'cost of revenue' != 'COST'
        self._sec_metric_re = _build_phrase_regex(metrics, ignore_case=True)
        self._sec_table_re = _build_phrase_regex(tables, ignore_case=True)
        self._sec_sector_re = _build_phrase_regex(sectors, ignore_case=True)
        self._sec_company_re = _build_phrase_regex(company_names, ignore_case=True)
        self._sec_ticker_re = _build_phrase_regex(tickers, ignore_case=False)

    def mask_sec_question(self, question: str) -> str:
        """Mask companies, tickers, sectors, metrics, tables, years, and numbers in an SEC question."""
        text = question.strip()

        # 1. Quoted string literals
        text = _QUOTED_STR_RE.sub("[VALUE]", text)

        # 2. Domain schema & financial concepts (longest-first per category)
        text = self._sec_metric_re.sub("[METRIC]", text)
        text = self._sec_table_re.sub("[TABLE]", text)
        text = self._sec_sector_re.sub("[SECTOR]", text)
        text = self._sec_company_re.sub("[COMPANY]", text)
        text = self._sec_ticker_re.sub("[COMPANY]", text)

        # 3. Clean possessives like "[COMPANY]'s" -> "[COMPANY]"
        text = _POSSESSIVE_CLEAN_RE.sub(r"\1", text)

        # 4. Temporal & numeric literals (years before generic numbers)
        text = _YEAR_RE.sub("[YEAR]", text)
        text = _CURRENCY_NUM_RE.sub("[NUM]", text)
        text = _PERCENT_NUM_RE.sub("[NUM]", text)
        text = _PLAIN_NUM_RE.sub("[NUM]", text)

        return _WHITESPACE_RE.sub(" ", text).strip()

    def _get_spider_patterns(self, db_id: str) -> tuple[re.Pattern[str], re.Pattern[str]]:
        """Introspect and cache compiled (table_regex, column_regex) for a Spider SQLite DB."""
        if db_id in self._spider_cache:
            return self._spider_cache[db_id]

        sqlite_path = self.spider_dir / "database" / db_id / f"{db_id}.sqlite"
        if not sqlite_path.is_file():
            logger.warning("Spider SQLite DB not found for db_id=%s; skipping schema masking.", db_id)
            empty_re = re.compile(r"(?!)")
            self._spider_cache[db_id] = (empty_re, empty_re)
            return self._spider_cache[db_id]

        table_terms: set[str] = set()
        col_terms: set[str] = set()

        uri = f"file:{sqlite_path.as_posix()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
        try:
            tables = [
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%';"
                ).fetchall()
            ]
            for tbl in tables:
                t_clean = tbl.strip()
                table_terms.add(t_clean)
                table_terms.add(t_clean.replace("_", " "))
                if not t_clean.lower().endswith("s"):
                    table_terms.add(f"{t_clean}s")
                    table_terms.add(f"{t_clean.replace('_', ' ')}s")

                for _, col_name, *_ in conn.execute(f'PRAGMA table_info("{tbl}");').fetchall():
                    c_clean = col_name.strip()
                    # Avoid masking ultra-generic English stop words like 'id' or 'name' alone
                    if len(c_clean) <= 2:
                        continue
                    col_terms.add(c_clean)
                    col_terms.add(c_clean.replace("_", " "))
                    if not c_clean.lower().endswith("s"):
                        col_terms.add(f"{c_clean}s")
                        col_terms.add(f"{c_clean.replace('_', ' ')}s")
        finally:
            conn.close()

        # Remove column terms that collide with table names so tables win
        col_terms -= table_terms

        table_re = _build_phrase_regex(table_terms, ignore_case=True)
        col_re = _build_phrase_regex(col_terms, ignore_case=True)
        self._spider_cache[db_id] = (table_re, col_re)
        return self._spider_cache[db_id]

    def mask_spider_question(self, question: str, db_id: str) -> str:
        """Mask quoted literals, database tables, database columns, years, and numbers for Spider."""
        text = question.strip()

        # 1. Quoted string values
        text = _QUOTED_STR_RE.sub("[VALUE]", text)

        # 2. Schema entities for this specific Spider database
        table_re, col_re = self._get_spider_patterns(db_id)
        text = table_re.sub("[TABLE]", text)
        text = col_re.sub("[COLUMN]", text)

        # 3. Clean possessives
        text = _POSSESSIVE_CLEAN_RE.sub(r"\1", text)

        # 4. Years & numbers
        text = _YEAR_RE.sub("[YEAR]", text)
        text = _PLAIN_NUM_RE.sub("[NUM]", text)

        return _WHITESPACE_RE.sub(" ", text).strip()

    def mask_question(
        self, question: str, domain: str = "sec", db_id: str = "sec_edgar"
    ) -> str:
        """Route a question to the appropriate domain masker."""
        if domain == "sec":
            return self.mask_sec_question(question)
        if domain == "spider":
            return self.mask_spider_question(question, db_id=db_id)
        raise ValueError(f"Unsupported domain for masking: {domain!r}")

    def mask_items(self, items: list[ExampleItem]) -> list[ExampleItem]:
        """Populate `masked_question` on every ExampleItem in-place and return the list."""
        for item in items:
            item.masked_question = self.mask_question(
                item.question, domain=item.domain, db_id=item.db_id
            )
        logger.info("Masked %d questions.", len(items))
        return items


if __name__ == "__main__":
    masker = QuestionMasker()

    sec_pool = masker.mask_items(load_sec_example_pool())
    sec_eval = masker.mask_items(load_sec_eval_questions())

    print("=== SEC Sample Masked Questions ===")
    for sample in sec_pool[:5] + sec_eval[:3]:
        print(f"[{sample.id}]")
        print(f"  RAW   : {sample.question}")
        print(f"  MASKED: {sample.masked_question}")

    spider_pool = masker.mask_items(load_spider_pool("train"))
    print("\n=== Spider Sample Masked Questions ===")
    for sample in spider_pool[:5]:
        print(f"[{sample.id} | db={sample.db_id}]")
        print(f"  RAW   : {sample.question}")
        print(f"  MASKED: {sample.masked_question}")