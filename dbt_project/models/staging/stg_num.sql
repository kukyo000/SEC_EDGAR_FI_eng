{{config(materialized='table')}}

with source_data as (select *from {{source('raw','num_raw')}}),

staged_data as (SELECT
            nullif(trim(adsh),'') as adsh,
            nullif(trim(tag),'') as tag,
            nullif(trim(version),'') as version,
            strptime(nullif(trim(ddate),''),'%Y%m%d')::date as value_end_date,

            --0 means a point in time (balance sheet), 4 means a full year, 1 means one quarter.
            cast(nullif(trim(qtrs),'') as int) as duration_quarters ,

            nullif(trim(uom),'')  as uom,
            nullif(trim(segments),'') as segments,
            nullif(trim(coreg),'') as coreg,
            cast(nullif(trim(value),'') as double) as value

            from source_data


)

select * from staged_data