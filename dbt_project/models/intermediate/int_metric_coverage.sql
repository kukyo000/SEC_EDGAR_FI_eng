{{ config(materialized='table') }}

with company_years as ( select distinct
        cik,
        ticker,
        fact_fiscal_year
        from {{ ref('int_facts_complete') }}
),

metrics as ( select distinct
        metric_name,
        statement
        from {{ ref('seed_metric_map') }}
        union all
        select 'free_cash_flow','cash_flow'
),

grid as ( select
        cy.cik,
        cy.ticker,
        cy.fact_fiscal_year,
        m.metric_name,
        m.statement
        from company_years as cy
        cross join metrics as m
),

coverage as ( select
        g.cik,
        g.ticker,
        g.fact_fiscal_year,
        g.metric_name,
        g.statement,
        (f.value is not null) as has_value,
        coalesce(f.is_derived, false) as is_derived
        from grid as g
        left join {{ ref('int_facts_complete') }} as f
        on g.cik = f.cik
        and g.fact_fiscal_year = f.fact_fiscal_year
        and g.metric_name = f.metric_name
    )

select * from coverage