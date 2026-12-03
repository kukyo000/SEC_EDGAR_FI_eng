-- One row per tracked company. Use it to find a company by name, ticker or sector and to see which fiscal years of data exist. Join to the fct tables on cik or ticker.
CREATE TABLE marts.dim_company (
    cik INTEGER, -- SEC Central Index Key, the unique company id.
    ticker VARCHAR, -- Stock ticker symbol, for example AAPL. | allowed: ['AAPL', 'AMZN', 'BAC', 'COST', 'CVX', 'GOOGL', 'INTC', 'JNJ', 'JPM', 'META', 'MSFT', 'NVDA', 'ORCL', 'PFE', 'PG', 'TSLA', 'UNH', 'V', 'WMT']
    company_name VARCHAR, -- Short plain company name, for example Apple. | allowed: ['Alphabet', 'Amazon', 'Apple', 'Bank of America', 'Chevron', 'Costco', 'Intel', 'JPMorgan Chase', 'Johnson & Johnson', 'Meta Platforms', 'Microsoft', 'NVIDIA', 'Oracle', 'Pfizer', 'Procter & Gamble', 'Tesla', 'UnitedHealth Group', 'Visa', 'Walmart']
    sector VARCHAR, -- GICS-style sector, for example Information Technology or Financials. | allowed: ['Communication Services', 'Consumer Discretionary', 'Consumer Staples', 'Energy', 'Financials', 'Health Care', 'Information Technology']
    legal_name VARCHAR, -- Company name as written in its most recent annual filing.
    sic INTEGER, -- Standard Industrial Classification code from the most recent annual filing.
    state VARCHAR, -- State of the company business address.
    city VARCHAR, -- City of the company business address.
    fiscal_year_end_month BIGINT, -- Month number (1 to 12) in which the company fiscal year ends.
    first_fiscal_year BIGINT, -- Earliest fiscal year with data for this company.
    last_fiscal_year BIGINT, -- Latest fiscal year with data for this company.
    fiscal_years_available BIGINT, -- Number of fiscal years with data for this company.
    PRIMARY KEY (cik)
);

-- A catalog of every metric column in the fct tables. Each row says which table and column holds the metric, what it means, its unit and which raw tags or formula it comes from.
CREATE TABLE marts.dim_metric (
    metric_name VARCHAR, -- Metric name, identical to the column name in the mart table. | allowed: ['capital_expenditures', 'cash_and_equivalents', 'cost_of_revenue', 'current_ratio', 'debt_to_equity', 'depreciation_amortization', 'diluted_shares', 'dividends_paid', 'effective_tax_rate_pct', 'eps_basic', 'eps_diluted', 'financing_cash_flow', 'free_cash_flow', 'free_cash_flow_margin_pct', 'gross_margin_pct', 'gross_profit', 'income_before_tax', 'income_tax_expense', 'interest_expense', 'investing_cash_flow', 'long_term_debt', 'net_income', 'net_income_growth_yoy_pct', 'net_margin_pct', 'operating_cash_flow', 'operating_expenses', 'operating_income', 'operating_margin_pct', 'rd_intensity_pct', 'research_and_development', 'return_on_assets_pct', 'return_on_equity_pct', 'revenue', 'revenue_growth_yoy_pct', 'selling_general_admin', 'share_repurchases', 'stockholders_equity', 'total_assets', 'total_current_assets', 'total_current_liabilities', 'total_liabilities', 'total_liabilities_and_equity']
    statement VARCHAR, -- Statement the metric belongs to, or ratio for calculated ratios.
    mart_table VARCHAR, -- Name of the mart table that holds this metric as a column. | allowed: ['fct_balance_sheet', 'fct_cash_flow', 'fct_financial_ratios', 'fct_income_statement']
    period_type VARCHAR, -- duration for flows over a period, instant for balances, calculated for ratios.
    unit VARCHAR, -- Unit of the metric, such as USD, USD/shares, shares, percent or ratio. | allowed: ['USD', 'USD/shares', 'percent', 'ratio', 'shares']
    description VARCHAR, -- Plain-English meaning of the metric.
    source_tags VARCHAR, -- Raw XBRL tags in priority order, or the formula for calculated metrics.
    can_be_derived BOOLEAN, -- True if this metric is calculated by us when the company does not report it.
    PRIMARY KEY (metric_name)
);

-- One row per company and fiscal year with balance sheet figures as columns, measured at the fiscal year end. Money amounts are in US dollars. Blank means the company does not report that figure.
CREATE TABLE marts.fct_balance_sheet (
    cik INTEGER, -- SEC Central Index Key of the company. Joins to dim_company.
    ticker VARCHAR, -- Stock ticker symbol of the company. Joins to dim_company.
    fiscal_year BIGINT, -- Calendar year in which the company fiscal year ends. | range: 2017..2025
    period_end_date DATE, -- Balance sheet date, the last day of the fiscal year.
    cash_and_equivalents DOUBLE, -- Cash and cash equivalents at fiscal year end, in US dollars.
    total_current_assets DOUBLE, -- Assets expected to turn into cash within a year, in US dollars.
    total_assets DOUBLE, -- Total assets at fiscal year end, in US dollars.
    total_current_liabilities DOUBLE, -- Obligations due within a year, in US dollars.
    total_liabilities DOUBLE, -- Total liabilities at fiscal year end, in US dollars. Calculated when not reported.
    total_liabilities_and_equity DOUBLE, -- Total liabilities plus equity, in US dollars. Equals total assets.
    stockholders_equity DOUBLE, -- Shareholders equity at fiscal year end, in US dollars.
    long_term_debt DOUBLE, -- Long-term debt due after one year, in US dollars.
    has_derived_values BOOLEAN, -- True if any figure in this row was calculated by us instead of reported.
    has_restated_values BOOLEAN -- True if any figure in this row differed between filings and the latest was used.
);

-- One row per company and fiscal year with cash flow figures as columns. Money amounts are in US dollars. Spending items such as capital expenditures, dividends and buybacks are positive numbers. Blank means the company does not report that figure.
CREATE TABLE marts.fct_cash_flow (
    cik INTEGER, -- SEC Central Index Key of the company. Joins to dim_company.
    ticker VARCHAR, -- Stock ticker symbol of the company. Joins to dim_company.
    fiscal_year BIGINT, -- Calendar year in which the company fiscal year ends. | range: 2017..2025
    period_end_date DATE, -- Last day of the fiscal year.
    operating_cash_flow DOUBLE, -- Net cash generated by operating activities, in US dollars.
    investing_cash_flow DOUBLE, -- Net cash used in investing activities, in US dollars. Usually negative.
    financing_cash_flow DOUBLE, -- Net cash from financing activities, in US dollars.
    capital_expenditures DOUBLE, -- Cash spent on property and equipment, in US dollars, as a positive number.
    depreciation_amortization DOUBLE, -- Depreciation and amortization expense, in US dollars.
    dividends_paid DOUBLE, -- Cash paid as dividends, in US dollars, as a positive number.
    share_repurchases DOUBLE, -- Cash spent buying back shares, in US dollars, as a positive number.
    free_cash_flow DOUBLE, -- Operating cash flow minus capital expenditures, in US dollars. Calculated by us.
    has_derived_values BOOLEAN, -- True if any figure in this row was calculated by us instead of reported.
    has_restated_values BOOLEAN -- True if any figure in this row differed between filings and the latest was used.
);

-- A data quality summary with one row per company and fiscal year. It shows how many of the expected metrics have a value, how many were calculated by us and which ones are missing. Useful for explaining gaps, for example banks that do not report cost of revenue.
CREATE TABLE marts.fct_data_coverage (
    cik INTEGER, -- SEC Central Index Key of the company. Joins to dim_company.
    ticker VARCHAR, -- Stock ticker symbol of the company.
    fiscal_year BIGINT, -- Calendar year in which the company fiscal year ends. | range: 2017..2025
    metrics_expected BIGINT, -- Number of metrics checked for this company and year.
    metrics_available BIGINT, -- Number of metrics that have a value.
    metrics_derived BIGINT, -- Number of metrics whose value was calculated by us.
    metrics_missing BIGINT, -- Number of metrics with no value.
    coverage_pct DOUBLE, -- Share of expected metrics that have a value, as a percentage.
    missing_metrics VARCHAR -- Comma separated list of the metrics with no value. Blank when nothing is missing.
);

-- One row per company and fiscal year with calculated ratios built from the income statement, balance sheet and cash flow tables. Percentages are numbers like 38.2 meaning 38.2 percent. A ratio is blank when its inputs are missing or its denominator is zero or not positive.
CREATE TABLE marts.fct_financial_ratios (
    cik INTEGER, -- SEC Central Index Key of the company. Joins to dim_company.
    ticker VARCHAR, -- Stock ticker symbol of the company. Joins to dim_company.
    fiscal_year BIGINT, -- Calendar year in which the company fiscal year ends. | range: 2017..2025
    period_end_date DATE, -- Last day of the fiscal year.
    gross_margin_pct DOUBLE, -- Gross profit as a percentage of revenue.
    operating_margin_pct DOUBLE, -- Operating income as a percentage of revenue.
    net_margin_pct DOUBLE, -- Net income as a percentage of revenue.
    free_cash_flow_margin_pct DOUBLE, -- Free cash flow as a percentage of revenue.
    rd_intensity_pct DOUBLE, -- Research and development spending as a percentage of revenue.
    effective_tax_rate_pct DOUBLE, -- Income tax expense as a percentage of pre-tax income.
    return_on_equity_pct DOUBLE, -- Net income as a percentage of year-end stockholders equity. Blank when equity is not positive.
    return_on_assets_pct DOUBLE, -- Net income as a percentage of year-end total assets.
    debt_to_equity DOUBLE, -- Long-term debt divided by stockholders equity. Blank when equity is not positive.
    current_ratio DOUBLE, -- Current assets divided by current liabilities.
    revenue_growth_yoy_pct DOUBLE, -- Revenue growth compared with the previous fiscal year. Blank for the first year.
    net_income_growth_yoy_pct DOUBLE -- Net income growth compared with the previous fiscal year. Blank for the first year or when previous net income is not positive.
);

-- One row per company and fiscal year with income statement figures as columns. Money amounts are in US dollars. Blank means the company does not report that figure.
CREATE TABLE marts.fct_income_statement (
    cik INTEGER, -- SEC Central Index Key of the company. Joins to dim_company.
    ticker VARCHAR, -- Stock ticker symbol of the company. Joins to dim_company.
    fiscal_year BIGINT, -- Calendar year in which the company fiscal year ends. | range: 2017..2025
    period_end_date DATE, -- Last day of the fiscal year.
    revenue DOUBLE, -- Total net revenue or sales for the fiscal year, in US dollars.
    cost_of_revenue DOUBLE, -- Direct cost of the goods and services sold, in US dollars.
    gross_profit DOUBLE, -- Revenue minus cost of revenue, in US dollars. Calculated when not reported.
    research_and_development DOUBLE, -- Spending on research and development, in US dollars.
    selling_general_admin DOUBLE, -- Selling, general and administrative expenses, in US dollars.
    operating_expenses DOUBLE, -- Total operating expenses, in US dollars.
    operating_income DOUBLE, -- Profit from core operations before interest and tax, in US dollars.
    interest_expense DOUBLE, -- Interest paid on debt, in US dollars.
    income_before_tax DOUBLE, -- Pre-tax income from continuing operations, in US dollars.
    income_tax_expense DOUBLE, -- Income tax expense for the year, in US dollars.
    net_income DOUBLE, -- Net income attributable to shareholders, in US dollars.
    eps_basic DOUBLE, -- Basic earnings per share, in US dollars per share.
    eps_diluted DOUBLE, -- Diluted earnings per share, in US dollars per share.
    diluted_shares DOUBLE, -- Weighted average diluted shares outstanding, as a share count.
    has_derived_values BOOLEAN, -- True if any figure in this row was calculated by us instead of reported.
    has_restated_values BOOLEAN -- True if any figure in this row differed between filings and the latest was used.
);
