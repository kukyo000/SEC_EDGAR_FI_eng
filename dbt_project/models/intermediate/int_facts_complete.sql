{{config(materialized='table')}}

with source_data as (select *from {{ ref('int_facts_deduped') }} ),

reported as (select *, false as is_derived from source_data),

gross_profit as ( select
            r.adsh,
            r.cik,
            r.ticker,
            r.filed_date,
            r.filing_fiscal_year,
            r.value_end_date,
            r.fact_fiscal_year,
            'gross_profit' as metric_name,
            'income_statement' as statement,
            'duration' as period_type,
            99 as priority,
            'derived: revenue - cost_of_revenue' as tag,
            'derived' as version,
            'USD' as uom,
            r.duration_quarters,
            r.value - c.value as value,
            (r.was_restated or c.was_restated) as was_restated,
            true as is_derived
            from source_data as r
            inner join source_data as c
            on r.cik = c.cik
            and r.fact_fiscal_year = c.fact_fiscal_year
            and c.metric_name = 'cost_of_revenue'
            left join source_data as g
            on r.cik = g.cik
            and r.fact_fiscal_year = g.fact_fiscal_year
            and g.metric_name = 'gross_profit'
            where r.metric_name = 'revenue'
            and g.cik is null
),

total_liabilities as (select
                r.adsh,
                r.cik,
                r.ticker,
                r.filed_date,
                r.filing_fiscal_year,
                r.value_end_date,
                r.fact_fiscal_year,
                'total_liabilities' as metric_name,
                'balance_sheet' as statement,
                'instant' as period_type,
                99 as priority,
                'derived: total_liabilities_and_equity - stockholders_equity' as tag,
                'derived' as version,
                'USD' as uom,
                r.duration_quarters,
                r.value - c.value as value,
                (r.was_restated or c.was_restated) as was_restated,
                true as is_derived
                from source_data as r
                inner join source_data as c
                on r.cik = c.cik
                and r.fact_fiscal_year = c.fact_fiscal_year
                and c.metric_name = 'stockholders_equity'
                left join source_data as g
                on r.cik = g.cik
                and r.fact_fiscal_year = g.fact_fiscal_year
                and g.metric_name = 'total_liabilities'
                where r.metric_name = 'total_liabilities_and_equity'
                and g.cik is null
),

free_cash_flow as (select
                r.adsh,
                r.cik,
                r.ticker,
                r.filed_date,
                r.filing_fiscal_year,
                r.value_end_date,
                r.fact_fiscal_year,
                'free_cash_flow' as metric_name,
                'cash_flow' as statement,
                'duration' as period_type,
                99 as priority,
                'derived: operating_cash_flow - capital_expenditures' as tag,
                'derived' as version,
                'USD' as uom,
                r.duration_quarters,
                r.value - c.value as value,
                (r.was_restated or c.was_restated) as was_restated,
                true as is_derived
                from source_data as r
                inner join source_data as c
                on r.cik = c.cik
                and r.fact_fiscal_year = c.fact_fiscal_year
                and c.metric_name = 'capital_expenditures'
                where r.metric_name = 'operating_cash_flow'
),

stack as (select * from reported
    union all by name
    select * from gross_profit
    union all by name
    select * from total_liabilities
    union all by name
    select * from free_cash_flow
)

select * from stack