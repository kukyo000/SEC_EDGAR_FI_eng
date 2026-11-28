{{config(materialized='view')}}

with source_data as (select * from {{source('raw','sub_raw')}}),

staged_data as (select
           nullif(TRIM(adsh),'') as adsh,
           cast(cik as int) as cik,
           nullif(trim(name),'') as company_name_sec,
           nullif(cast (sic as int),'') as sic,
           nullif(trim(fye),'') as fiscal_year_end_mmdd,
           nullif(trim(form),'') as form,
           strptime(nullif(trim(period),''), '%Y%m%d')::date as period_end_date,
           nullif(cast (fy as int),'') as sec_fy,
           nullif(trim(fp),'') as sec_fp,
           cast(strptime(nullif(trim(filed),''), '%Y%m%d') as date) as filed_date,
           strptime(left(nullif(trim(accepted),''),19),'%Y-%m-%d %H:%M:%S') as accepted_at,
           case prevrpt
                when '0' then False
                when '1' then True 
                else NULL
                end as is_amended_later,
            nullif(trim(stprba),'') as state,
            nullif(trim(cityba),'') as city

           from source_data  
 )

 select * from staged_data