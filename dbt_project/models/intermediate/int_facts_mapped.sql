{{ config(materialized='table') }}

with source_data as (select
                n.adsh,
                f.cik,
                f.ticker,
                f.filed_date,
                f.fiscal_year as filing_fiscal_year,
                n.value_end_date,
                year(n.value_end_date) as fact_fiscal_year,
                m.metric_name,
                m.statement,
                m.period_type,
                m.priority,
                m.unit,
                n.tag,
                n.version,
                n.uom,
                n.duration_quarters,
                n.segments,
                n.coreg,
                n.value
                
                from {{ ref('stg_num') }} as n
                inner join {{ ref('int_filings') }} as f
                on n.adsh = f.adsh
                inner join {{ ref('seed_metric_map') }} as m
                on n.tag = m.tag
),

filtered_data as (select *from source_data
            where segments is null
            and coreg is null
            and value is not null
            and uom = unit
            and version like 'us-gaap%'
            and ((period_type = 'duration' and duration_quarters = 4) or (period_type = 'instant' and duration_quarters = 0))
            and fact_fiscal_year >= {{ var('first_fiscal_year', 2017) }}
)

select adsh,
cik,
ticker,
filed_date,
filing_fiscal_year,
value_end_date,
fact_fiscal_year,
metric_name,
statement,
period_type,
priority,
tag,
version,
uom,
duration_quarters,
value

from filtered_data