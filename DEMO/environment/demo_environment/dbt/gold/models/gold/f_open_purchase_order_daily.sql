{{ config(pre_hook=[
  "create index if not exists ix_revision_entity_effective on {{ source('silver','document_revision') }} (entity_type,entity_id,effective_at desc,raw_record_id desc)",
  "create index if not exists ix_receipt_order_date on {{ ref('f_goods_receipt_item') }} (purchase_order_item_id,received_at) include (accepted_quantity)",
  "analyze {{ source('silver','document_revision') }}",
  "analyze {{ ref('f_goods_receipt_item') }}",
  "analyze {{ source('silver','exchange_rate') }}"
]) }}
select p.purchase_order_item_id||':'||d.snapshot_date as open_purchase_order_daily_id,
 p.purchase_order_item_id,p.purchase_order_id,d.snapshot_date as snapshot_date,'{{ var("snapshot_grain", "day") }}'::text as snapshot_grain,p.ordered_at,
 p.supplier_id,p.supplier_sk,p.supplier_name,p.organisation_id,p.organisation_sk,p.organisation_name,
 p.category_id,p.category_name,p.currency_code,p.unit_code,v.quantity,v.cancelled_quantity,
 coalesce(r.accepted_quantity,0) as accepted_quantity,
 v.quantity-v.cancelled_quantity-coalesce(r.accepted_quantity,0) as remaining_quantity_raw,
 greatest(0,v.quantity-v.cancelled_quantity-coalesce(r.accepted_quantity,0)) as remaining_quantity,
 greatest(0,v.quantity-v.cancelled_quantity-coalesce(r.accepted_quantity,0))*v.unit_price as remaining_net_amount,
 round(greatest(0,v.quantity-v.cancelled_quantity-coalesce(r.accepted_quantity,0))*v.unit_price*
 case when p.currency_code='EUR' then 1 else fx.rate end,2) as remaining_net_amount_eur,
 case when p.currency_code='EUR' then 1 else fx.rate end is not null as consolidated
from {{ ref('f_purchase_order_item') }} p
cross join lateral {{ snapshot_dates('p.ordered_at') }} d
join lateral (select (payload->>'quantity')::numeric as quantity,coalesce((payload->>'cancelled_quantity')::numeric,0) as cancelled_quantity,(payload->>'unit_price')::numeric as unit_price from {{ source('silver', 'document_revision') }} v where v.entity_type='purchase_order_item' and v.entity_id=p.purchase_order_item_id and v.effective_at<d.snapshot_date+interval '1 day' order by v.effective_at desc,v.raw_record_id desc limit 1) v on true
left join lateral (select sum(accepted_quantity) as accepted_quantity from {{ ref('f_goods_receipt_item') }} r where r.purchase_order_item_id=p.purchase_order_item_id and r.received_at<=d.snapshot_date) r on true
left join lateral (select min(rate) as rate from {{ source('silver', 'exchange_rate') }} r where r.rate_date=d.snapshot_date and r.from_currency=p.currency_code and r.to_currency='EUR' and r.rate_type='daily' having count(*)=1 and min(rate)>0) fx on true
