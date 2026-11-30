{{ config(materialized='table') }}

select cik,
ticker,
fact_fiscal_year as fiscal_year,
max(value_end_date) as period_end_date,
max(case when metric_name = 'cash_and_equivalents' then value end) as cash_and_equivalents,
max(case when metric_name = 'total_current_assets' then value end) as total_current_assets,
max(case when metric_name = 'total_assets' then value end) as total_assets,
max(case when metric_name = 'total_current_liabilities' then value end) as total_current_liabilities,
max(case when metric_name = 'total_liabilities' then value end) as total_liabilities,
max(case when metric_name = 'total_liabilities_and_equity' then value end) as total_liabilities_and_equity,
max(case when metric_name = 'stockholders_equity' then value end) as stockholders_equity,
max(case when metric_name = 'long_term_debt' then value end) as long_term_debt,
bool_or(is_derived) as has_derived_values,
bool_or(was_restated) as has_restated_values
from {{ ref('int_facts_complete') }}
where statement = 'balance_sheet'
group by cik, ticker, fact_fiscal_year