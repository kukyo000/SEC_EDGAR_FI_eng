select distinct
    m.tag,
    m.period_type as seed_period_type,
    t.period_type as tag_period_type,
    t.is_custom,
    t.is_abstract
from {{ ref('seed_metric_map') }} as m
inner join {{ ref('stg_tag') }} as t
    on t.tag = m.tag
where t.is_custom
   or t.is_abstract
   or t.period_type is distinct from m.period_type