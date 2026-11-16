select open_purchase_order_daily_id as resource_id,snapshot_date,snapshot_grain
from {{ ref('f_open_purchase_order_daily') }}
where snapshot_grain<>'{{ var("snapshot_grain", "day") }}'
 or snapshot_date>'{{ var("reporting_date", "2026-01-01") }}'::date
{% if var('snapshot_grain', 'day') == 'month' %}
 or snapshot_date<>(date_trunc('month',snapshot_date)+interval '1 month - 1 day')::date
{% endif %}
union all
select invoice_balance_daily_id,snapshot_date,snapshot_grain
from {{ ref('f_invoice_balance_daily') }}
where snapshot_grain<>'{{ var("snapshot_grain", "day") }}'
 or snapshot_date>'{{ var("reporting_date", "2026-01-01") }}'::date
{% if var('snapshot_grain', 'day') == 'month' %}
 or snapshot_date<>(date_trunc('month',snapshot_date)+interval '1 month - 1 day')::date
{% endif %}
