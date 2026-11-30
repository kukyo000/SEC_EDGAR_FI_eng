{{ config(materialized='table') }}

select cik,
ticker,
fact_fiscal_year as fiscal_year,
max(value_end_date) as period_end_date,
max(case when metric_name = 'revenue' then value end) as revenue,
max(case when metric_name = 'cost_of_revenue' then value end) as cost_of_revenue,
max(case when metric_name = 'gross_profit' then value end) as gross_profit,
max(case when metric_name = 'research_and_development' then value end) as research_and_development,
max(case when metric_name = 'selling_general_admin' then value end) as selling_general_admin,
max(case when metric_name = 'operating_expenses' then value end) as operating_expenses,
max(case when metric_name = 'operating_income' then value end) as operating_income,
max(case when metric_name = 'interest_expense' then value end) as interest_expense,
max(case when metric_name = 'income_before_tax' then value end) as income_before_tax,
max(case when metric_name = 'income_tax_expense' then value end) as income_tax_expense,
max(case when metric_name = 'net_income' then value end) as net_income,
max(case when metric_name = 'eps_basic' then value end) as eps_basic,
max(case when metric_name = 'eps_diluted' then value end) as eps_diluted,
max(case when metric_name = 'diluted_shares' then value end) as diluted_shares,
bool_or(is_derived) as has_derived_values,
bool_or(was_restated) as has_restated_values
from {{ ref('int_facts_complete') }}
where statement = 'income_statement'
group by cik, ticker, fact_fiscal_year