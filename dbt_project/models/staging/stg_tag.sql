{{config(materialized='view')}}

with source_data as (SELECT * from {{source('raw','tag_raw')}}),


staged_data as ( SELECT
           nullif(trim(tag),'') as tag,
           nullif(trim(version),'') as version,
           case trim(custom)
                when '0' then False
                when '1' then True 
            end as is_custom,
            case trim(abstract)
                when '0' then False
                when '1' then True 
            end as is_abstract,
            nullif(trim(datatype),'') as data_type,
            case trim(iord)
                 when 'I' then 'instant'
                 when 'D' then 'duration'
                 else NULL
            end as period_type,
            case trim(crdr)
                 when 'C' then 'credit'
                 when 'D' then 'debit'
            end as credit_debit,
            nullif(trim(tlabel),'') as tag_label

            from source_data

),

deduped_data as (select DISTINCT *from staged_data),

ranked as (SELECT * ,row_number () over (partition by tag, version order by tag_label asc nulls last) as row_num from deduped_data)

select * exclude(row_num) from ranked where row_num =1