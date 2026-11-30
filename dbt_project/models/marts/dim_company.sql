{{ config(materialized='table') }}

with ranked_filings as ( select
        cik,
        company_name_sec,
        sic,
        state,
        city,
        period_end_date,
        row_number() over (partition by cik order by filed_date desc, adsh desc) as row_num
        from {{ ref('int_filings') }}
),

latest_filing as ( select *
    from ranked_filings
    where row_num = 1
),

year_range as ( select
        cik,
        min(fact_fiscal_year) as first_fiscal_year,
        max(fact_fiscal_year) as last_fiscal_year,
        count(distinct fact_fiscal_year) as fiscal_years_available
        from {{ ref('int_facts_complete') }}
        group by cik
)

select
    c.cik,
    c.ticker,
    c.company_name,
    c.sector,
    l.company_name_sec as legal_name,
    l.sic,
    l.state,
    l.city,
    month(l.period_end_date) as fiscal_year_end_month,
    y.first_fiscal_year,
    y.last_fiscal_year,
    y.fiscal_years_available
    from {{ ref('seed_companies') }} as c
    left join latest_filing as l
    on c.cik = l.cik
    left join year_range as y
    on c.cik = y.cik