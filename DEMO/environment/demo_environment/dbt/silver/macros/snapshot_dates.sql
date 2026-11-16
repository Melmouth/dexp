{% macro snapshot_dates(start_date) -%}
(
{% if var('snapshot_grain', 'day') == 'month' %}
 select (month_start + interval '1 month - 1 day')::date as snapshot_date
 from generate_series(date_trunc('month', {{ start_date }})::date,
   date_trunc('month', '{{ var("reporting_date", "2026-01-01") }}'::date)::date,
   interval '1 month') month_start
 where (month_start + interval '1 month - 1 day')::date <= '{{ var("reporting_date", "2026-01-01") }}'::date
{% else %}
 select day::date as snapshot_date
 from generate_series({{ start_date }}, '{{ var("reporting_date", "2026-01-01") }}'::date, interval '1 day') day
{% endif %}
)
{%- endmacro %}
