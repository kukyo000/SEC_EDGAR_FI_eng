import re
import sqlite3
from contextlib import closing
from pathlib import Path

import duckdb

from src.config import config
from src.logging_setup import get_logger
from src.text_to_sql.example_pool import ExampleItem

# Run verification via: python -m src.text_to_sql.masker

logger = get_logger(__name__)


def _phrases(text: str) -> list[str]:
    """Split a '|'-separated (newlines allowed) vocabulary string into phrases."""
    return [p.strip() for p in text.replace("\n", "|").split("|") if p.strip()]


# Natural-language aliases alongside exact dim_metric names (the DuckDB lookup below adds the live ones)
SEC_METRIC_PHRASES = _phrases("""
capital_expenditures | capital expenditures | capex | cash_and_equivalents | cash and cash equivalents
| cash and equivalents | cost_of_revenue | cost of revenue | current_ratio | current ratio | debt_to_equity
| debt-to-equity | debt to equity | depreciation_amortization | depreciation and amortization
| depreciation amortization | d&a | diluted_shares | diluted shares | dividends_paid | dividends paid
| effective_tax_rate_pct | effective tax rate percentage | effective tax rate | eps_basic | basic eps
| basic earnings per share | eps_diluted | diluted eps | diluted earnings per share | eps
| financing_cash_flow | financing cash flow | free_cash_flow_margin_pct | free cash flow margin percentage
| free cash flow margin | free_cash_flow | free cash flow | fcf | gross_margin_pct
| gross margin percentage | gross margin | gross_profit | gross profit | income_before_tax
| income before tax | pre-tax income | pretax income | income_tax_expense | income tax expense
| interest_expense | interest expense | investing_cash_flow | investing cash flow | long_term_debt
| long-term debt | long term debt | net_income_growth_yoy_pct | net income growth year-over-year
| net income growth yoy | net income growth | net_income | net income | net_margin_pct
| net margin percentage | net margin | operating_cash_flow | operating cash flow | ocf
| operating_expenses | operating expenses | opex | operating_income | operating income
| operating_margin_pct | operating margin percentage | operating margin | rd_intensity_pct
| r&d intensity percentage | r&d intensity | research_and_development | research and development | r&d
| return_on_assets_pct | return on assets | roa | return_on_equity_pct | return on equity | roe
| revenue_growth_yoy_pct | revenue growth year-over-year | revenue growth yoy | revenue growth | revenue
| selling_general_admin | selling, general and administrative | selling general admin | sg&a
| share_repurchases | share repurchases | buybacks | stockholders_equity | stockholders' equity
| stockholders equity | shareholders' equity | shareholders equity | total_assets | total assets
| total_current_assets | total current assets | current assets | total_current_liabilities
| total current liabilities | current liabilities | total_liabilities_and_equity
| total liabilities and equity | total_liabilities | total liabilities
| working capital | net debt | ebitda | interest coverage ratio | interest coverage | asset turnover
| equity multiplier | data coverage percentage | data coverage | coverage_pct | missing_metrics
| missing metrics | has_derived_values | derived values | has_restated_values | restated values
| restated figures
""")
FALLBACK_COMPANY_NAMES = _phrases("""
Alphabet | Amazon | Apple | Bank of America | Chevron | Costco | Intel | JPMorgan Chase | JPMorgan
| Johnson & Johnson | Meta Platforms | Meta | Microsoft | NVIDIA | Oracle | Pfizer | Procter & Gamble
| Tesla | UnitedHealth Group | UnitedHealth | Visa | Walmart
""")
FALLBACK_SECTORS = _phrases("""
Communication Services | Consumer Discretionary | Consumer Staples | Energy | Financials | Health Care
| Information Technology
""")
SEC_TABLE_PHRASES = _phrases("""
dim_company | dim_metric | fct_balance_sheet | fct_cash_flow | fct_data_coverage | fct_financial_ratios
| fct_income_statement | income statement | balance sheet | cash flow
""")

_QUOTED_RE = re.compile(r"'[^']*'|\"[^\"]*\"")
_YEAR_RE = re.compile(r"\b(?:19|20)\d{2}\b")
_CURRENCY_RE = re.compile(
    r"\$\s*\d+(?:,\d{3})*(?:\.\d+)?(?:\s*(?:billion|million|thousand|bn|mn|b|m|k))?\b", re.IGNORECASE
)
_PERCENT_RE = re.compile(r"\b\d+(?:\.\d+)?\s*(?:%|percent|percentage points|pts)\b", re.IGNORECASE)
_NUM_RE = re.compile(r"\b\d+(?:,\d{3})*(?:\.\d+)?\b")
_POSSESSIVE_RE = re.compile(r"(\[(?:COMPANY|TABLE|COLUMN)\])(?:'s|’s)\b")


def _phrase_re(phrases: set[str], ignore_case: bool = True) -> re.Pattern[str]:
    """Longest-first alternation with word-like boundaries (lookarounds, so '&' and '%' inside phrases work)."""
    terms = sorted({p.strip() for p in phrases if p.strip()}, key=len, reverse=True)
    if not terms:
        return re.compile(r"(?!)")  # never matches
    pattern = r"(?<![A-Za-z0-9_])(?:" + "|".join(map(re.escape, terms)) + r")(?![A-Za-z0-9_])"
    return re.compile(pattern, re.IGNORECASE if ignore_case else 0)


def _variants(name: str) -> set[str]:
    """`order_item` -> itself, 'order item', and plurals (unless it already ends in 's')."""
    spaced = name.replace("_", " ")
    out = {name, spaced}
    if not name.lower().endswith("s"):
        out |= {name + "s", spaced + "s"}
    return out


def _apply(text: str, steps: list[tuple[re.Pattern[str], str]]) -> str:
    for rx, replacement in steps:
        text = rx.sub(replacement, text)
    return " ".join(text.split())


class QuestionMasker:
    """Replaces entities, schema names and literals in questions with placeholders for DAIL-SQL retrieval."""

    def __init__(self, spider_dir: Path | None = None) -> None:
        self.spider_dir = Path(
            spider_dir or getattr(config, "SPIDER_DIR", config.project_root / "data" / "spider")
        )
        self._spider_cache: dict[str, list[tuple[re.Pattern[str], str]]] = {}

        tickers = set(getattr(config, "company_ticker_dict", {}))
        companies, sectors = set(FALLBACK_COMPANY_NAMES), set(FALLBACK_SECTORS)
        metrics, tables = set(SEC_METRIC_PHRASES), set(SEC_TABLE_PHRASES)
        try:  # add live vocabulary from the marts when the warehouse exists
            with closing(duckdb.connect(str(config.DB_FILE_PATH), read_only=True)) as conn:
                for t, c, s in conn.execute("SELECT ticker, company_name, sector FROM marts.dim_company").fetchall():
                    for target, v in ((tickers, t), (companies, c), (sectors, s)):
                        if v:
                            target.add(str(v).strip())
                for name, table in conn.execute("SELECT metric_name, mart_table FROM marts.dim_metric").fetchall():
                    if name:
                        metrics |= {name.strip(), name.strip().replace("_", " ")}
                    if table:
                        tables.add(table.strip())
        except Exception as exc:
            logger.warning("Could not read live SEC vocab from DuckDB (%s); using fallback.", exc)

        # Order matters: metrics/tables before case-sensitive tickers so 'cost of revenue' != 'COST'
        self._sec_steps = [
            (_QUOTED_RE, "[VALUE]"),
            (_phrase_re(metrics), "[METRIC]"),
            (_phrase_re(tables), "[TABLE]"),
            (_phrase_re(sectors), "[SECTOR]"),
            (_phrase_re(companies), "[COMPANY]"),
            (_phrase_re(tickers, ignore_case=False), "[COMPANY]"),
            (_POSSESSIVE_RE, r"\1"),  # "[COMPANY]'s" -> "[COMPANY]"
            (_YEAR_RE, "[YEAR]"),  # years before generic numbers
            (_CURRENCY_RE, "[NUM]"),
            (_PERCENT_RE, "[NUM]"),
            (_NUM_RE, "[NUM]"),
        ]

    def mask_sec_question(self, question: str) -> str:
        """Mask companies, tickers, sectors, metrics, tables, years and numbers."""
        return _apply(question.strip(), self._sec_steps)

    def _spider_steps(self, db_id: str) -> list[tuple[re.Pattern[str], str]]:
        """Build (and cache) the masking steps from a Spider database's own tables and columns."""
        if db_id not in self._spider_cache:
            tables: set[str] = set()
            cols: set[str] = set()
            path = self.spider_dir / "database" / db_id / f"{db_id}.sqlite"
            if path.is_file():
                with closing(sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)) as conn:
                    rows = conn.execute(
                        "SELECT m.name, p.name FROM sqlite_master m, pragma_table_info(m.name) p "
                        "WHERE m.type = 'table' AND m.name NOT LIKE 'sqlite_%'"
                    ).fetchall()
                for table, col in rows:
                    tables |= _variants(table.strip())
                    if len(col.strip()) > 2:  # skip 'id'-style columns that are plain English
                        cols |= _variants(col.strip())
            else:
                logger.warning("Spider SQLite DB not found for db_id=%s; skipping schema masking.", db_id)
            cols -= tables  # tables win on collisions
            self._spider_cache[db_id] = [
                (_QUOTED_RE, "[VALUE]"),
                (_phrase_re(tables), "[TABLE]"),
                (_phrase_re(cols), "[COLUMN]"),
                (_POSSESSIVE_RE, r"\1"),
                (_YEAR_RE, "[YEAR]"),
                (_NUM_RE, "[NUM]"),
            ]
        return self._spider_cache[db_id]

    def mask_spider_question(self, question: str, db_id: str) -> str:
        """Mask quoted literals, this database's tables and columns, years and numbers."""
        return _apply(question.strip(), self._spider_steps(db_id))

    def mask_question(self, question: str, domain: str = "sec", db_id: str = "sec_edgar") -> str:
        """Route a question to the right domain masker."""
        if domain == "sec":
            return self.mask_sec_question(question)
        if domain == "spider":
            return self.mask_spider_question(question, db_id=db_id)
        raise ValueError(f"Unsupported domain for masking: {domain!r}")

    def mask_items(self, items: list[ExampleItem]) -> list[ExampleItem]:
        """Fill `masked_question` on every ExampleItem in place and return the list."""
        for item in items:
            item.masked_question = self.mask_question(item.question, domain=item.domain, db_id=item.db_id)
        logger.info("Masked %d questions.", len(items))
        return items


if __name__ == "__main__":
    from src.text_to_sql.example_pool import load_sec_eval_questions, load_sec_example_pool, load_spider_pool

    masker = QuestionMasker()
    samples = (
        masker.mask_items(load_sec_example_pool())[:5]
        + masker.mask_items(load_sec_eval_questions())[:3]
        + masker.mask_items(load_spider_pool("train"))[:5]
    )
    for s in samples:
        print(f"[{s.id} | db={s.db_id}]\n  RAW   : {s.question}\n  MASKED: {s.masked_question}")