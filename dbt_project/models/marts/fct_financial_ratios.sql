{{ config(materialized='table') }}

with joined as ( select
        i.cik,
        i.ticker,
        i.fiscal_year,
        i.period_end_date,
        i.revenue,
        i.gross_profit,
        i.operating_income,
        i.net_income,
        i.research_and_development,
        i.income_before_tax,
        i.income_tax_expense,
        b.total_assets,
        b.total_current_assets,
        b.total_current_liabilities,
        b.stockholders_equity,
        b.long_term_debt,
        c.free_cash_flow
        from {{ ref('fct_income_statement') }} as i
        left join {{ ref('fct_balance_sheet') }} as b
        on i.cik = b.cik
        and i.fiscal_year = b.fiscal_year
        left join {{ ref('fct_cash_flow') }} as c
        on i.cik = c.cik
        and i.fiscal_year = c.fiscal_year
),

with_previous as ( select *,
        lag(fiscal_year) over (partition by cik order by fiscal_year) as previous_fiscal_year,
        lag(revenue) over (partition by cik order by fiscal_year) as previous_revenue,
        lag(net_income) over (partition by cik order by fiscal_year) as previous_net_income
        from joined
)

select
cik,
ticker,
fiscal_year,
period_end_date,
round(100.0 * gross_profit / nullif(revenue, 0), 2) as gross_margin_pct,
round(100.0 * operating_income / nullif(revenue, 0), 2) as operating_margin_pct,
round(100.0 * net_income / nullif(revenue, 0), 2) as net_margin_pct,
round(100.0 * free_cash_flow / nullif(revenue, 0), 2) as free_cash_flow_margin_pct,
round(100.0 * research_and_development / nullif(revenue, 0), 2) as rd_intensity_pct,
round(100.0 * income_tax_expense / nullif(income_before_tax, 0), 2) as effective_tax_rate_pct,
case
    when stockholders_equity > 0
    then round(100.0 * net_income / stockholders_equity, 2)
end as return_on_equity_pct,
round(100.0 * net_income / nullif(total_assets, 0), 2) as return_on_assets_pct,
case
    when stockholders_equity > 0
    then round(long_term_debt / stockholders_equity, 2)
end as debt_to_equity,
round(total_current_assets / nullif(total_current_liabilities, 0), 2) as current_ratio,
case
    when previous_fiscal_year = fiscal_year - 1 and previous_revenue > 0
    then round(100.0 * (revenue - previous_revenue) / previous_revenue, 2)
end as revenue_growth_yoy_pct,
case
    when previous_fiscal_year = fiscal_year - 1 and previous_net_income > 0
    then round(100.0 * (net_income - previous_net_income) / previous_net_income, 2)
end as net_income_growth_yoy_pct
from with_previous