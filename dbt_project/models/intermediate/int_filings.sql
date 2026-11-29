{{ config(materialized='table') }}

with source_data as (select
                s.adsh,
                s.cik,
                c.ticker,
                c.company_name,
                s.company_name_sec,
                c.sector,
                s.sic,
                s.form,
                s.period_end_date,
                year(s.period_end_date) as fiscal_year,
                s.sec_fy,
                s.filed_date,
                s.accepted_at,
                s.is_amended_later,
                s.state,
                s.city
                
                from {{ ref('stg_sub') }} as s
                inner join {{ ref('seed_companies') }} as c
                on s.cik = c.cik
),

itmd_data as (select *from source_data where form = '10-K')

select * from itmd_data