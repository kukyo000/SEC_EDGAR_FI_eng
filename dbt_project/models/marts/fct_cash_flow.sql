{{ config(materialized='table') }}

select cik,
ticker,
fact_fiscal_year as fiscal_year,
max(value_end_date) as period_end_date,
max(case when metric_name = 'operating_cash_flow' then value end) as operating_cash_flow,
max(case when metric_name = 'investing_cash_flow' then value end) as investing_cash_flow,
max(case when metric_name = 'financing_cash_flow' then value end) as financing_cash_flow,
max(case when metric_name = 'capital_expenditures' then value end) as capital_expenditures,
max(case when metric_name = 'depreciation_amortization' then value end) as depreciation_amortization,
max(case when metric_name = 'dividends_paid' then value end) as dividends_paid,
max(case when metric_name = 'share_repurchases' then value end) as share_repurchases,
max(case when metric_name = 'free_cash_flow' then value end) as free_cash_flow,
bool_or(is_derived) as has_derived_values,
bool_or(was_restated) as has_restated_values
from {{ ref('int_facts_complete') }}
where statement = 'cash_flow'
group by cik, ticker, fact_fiscal_year