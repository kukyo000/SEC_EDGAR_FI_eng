{{config(materialized='table')}}

with source_data as (select *from {{ref('int_facts_mapped')}} ),

ranked as (select*,
        row_number() over (partition by cik, fact_fiscal_year, metric_name
            order by filed_date desc, priority asc, value_end_date desc, adsh asc) as row_num,
        min(value) over (partition by cik, fact_fiscal_year, metric_name)!= max(value)
         over (partition by cik, fact_fiscal_year, metric_name) as was_restated
    from source_data
)

select * exclude (row_num) from ranked where row_num = 1