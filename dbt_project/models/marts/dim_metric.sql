{{ config(materialized='table') }}

with seed_metrics as ( select
        metric_name,
        statement,
        period_type,
        unit,
        min_by(description, priority) as description,
        string_agg(tag, ', ' order by priority) as source_tags
        from {{ ref('seed_metric_map') }}
        group by metric_name, statement, period_type, unit
),

derived_metrics as ( select
        'free_cash_flow' as metric_name,
        'cash_flow' as statement,
        'duration' as period_type,
        'USD' as unit,
        'Operating cash flow minus capital expenditures' as description,
        'derived from operating_cash_flow and capital_expenditures' as source_tags
),

ratio_metrics as ( select *from 
    (values ('gross_margin_pct', 'ratio', 'calculated', 'percent', 'Gross profit as a percentage of revenue', '100 * gross_profit / revenue'),
            ('operating_margin_pct', 'ratio', 'calculated', 'percent', 'Operating income as a percentage of revenue', '100 * operating_income / revenue'),
            ('net_margin_pct', 'ratio', 'calculated', 'percent', 'Net income as a percentage of revenue', '100 * net_income / revenue'),
            ('free_cash_flow_margin_pct', 'ratio', 'calculated', 'percent', 'Free cash flow as a percentage of revenue', '100 * free_cash_flow / revenue'),
            ('rd_intensity_pct', 'ratio', 'calculated', 'percent', 'Research and development spending as a percentage of revenue', '100 * research_and_development / revenue'),
            ('effective_tax_rate_pct', 'ratio', 'calculated', 'percent', 'Income tax expense as a percentage of pre-tax income', '100 * income_tax_expense / income_before_tax'),
            ('return_on_equity_pct', 'ratio', 'calculated', 'percent', 'Net income as a percentage of year-end stockholders equity, blank when equity is not positive', '100 * net_income / stockholders_equity'),
            ('return_on_assets_pct', 'ratio', 'calculated', 'percent', 'Net income as a percentage of year-end total assets', '100 * net_income / total_assets'),
            ('debt_to_equity', 'ratio', 'calculated', 'ratio', 'Long-term debt divided by stockholders equity, blank when equity is not positive', 'long_term_debt / stockholders_equity'),
            ('current_ratio', 'ratio', 'calculated', 'ratio', 'Current assets divided by current liabilities', 'total_current_assets / total_current_liabilities'),
            ('revenue_growth_yoy_pct', 'ratio', 'calculated', 'percent', 'Revenue growth compared with the previous fiscal year', '100 * (revenue - previous revenue) / previous revenue'),
            ('net_income_growth_yoy_pct', 'ratio', 'calculated', 'percent', 'Net income growth compared with the previous fiscal year, blank when previous net income is not positive', '100 * (net_income - previous net_income) / previous net_income'))
             as t(metric_name, statement, period_type, unit, description, source_tags)
),

all_metrics as (
    select * from seed_metrics
    union all
    select * from derived_metrics
    union all
    select * from ratio_metrics
)

select
    metric_name,
    statement,
    case statement
        when 'income_statement' then 'fct_income_statement'
        when 'balance_sheet' then 'fct_balance_sheet'
        when 'cash_flow' then 'fct_cash_flow'
        when 'ratio' then 'fct_financial_ratios'
    end as mart_table,
    period_type,
    unit,
    description,
    source_tags,
    metric_name in ('gross_profit', 'total_liabilities', 'free_cash_flow') as can_be_derived
    from all_metrics