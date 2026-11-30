{{ config(materialized='table') }}

select cik,
ticker,
fact_fiscal_year as fiscal_year,
count(*) as metrics_expected,
count(*) filter (where has_value) as metrics_available,
count(*) filter (where is_derived) as metrics_derived,
count(*) filter (where not has_value) as metrics_missing,
round(100.0 * count(*) filter (where has_value) / count(*), 1) as coverage_pct,
string_agg(metric_name, ', ' order by metric_name) filter (where not has_value) as missing_metrics
from {{ ref('int_metric_coverage') }}
group by cik, ticker, fact_fiscal_year