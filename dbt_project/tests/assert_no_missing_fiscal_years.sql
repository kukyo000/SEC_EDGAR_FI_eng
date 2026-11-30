{{ config(severity='warn') }}

with bounds as ( select
        ticker,
        min(fiscal_year) as first_year,
        max(fiscal_year) as last_year
        from {{ ref('fct_income_statement') }}
        group by ticker
),

expected as ( select
        ticker,
        unnest(range(first_year, last_year + 1)) as fiscal_year
        from bounds
)

select
e.ticker,
e.fiscal_year
from expected as e
left join {{ ref('fct_income_statement') }} as f
on e.ticker = f.ticker
and e.fiscal_year = f.fiscal_year
where f.ticker is null