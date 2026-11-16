select l.goods_receipt_item_id,l.goods_receipt_id,l.purchase_order_item_id,h.received_at,
 p.purchase_order_id,p.supplier_id,p.supplier_name,p.organisation_id,p.organisation_name,p.category_id,p.category_name,
 sup.supplier_sk,org.organisation_sk,cat.product_category_sk,prod.product_sk,p.user_id,p.establishment_id,
 l.unit_code,l.quantity,l.accepted_quantity,l.rejected_quantity,p.unit_price,
 l.accepted_quantity*p.unit_price as accepted_net_amount,
 round(l.accepted_quantity*p.unit_price*case when p.currency_code='EUR' then 1 else fx.rate end,2) as accepted_net_amount_eur,
 l.raw_record_id
from {{ source('silver', 'goods_receipt_item') }} l join {{ source('silver', 'goods_receipt') }} h using(goods_receipt_id)
join {{ ref('f_purchase_order_item') }} p using(purchase_order_item_id)
join {{ source('silver', 'd_supplier') }} sup on sup.supplier_id=p.supplier_id and h.received_at>=sup._record_start_date and (sup._record_end_date is null or h.received_at<sup._record_end_date)
join {{ source('silver', 'd_organisation') }} org on org.organisation_id=p.organisation_id and h.received_at>=org._record_start_date and (org._record_end_date is null or h.received_at<org._record_end_date)
left join {{ source('silver', 'd_product_category') }} cat on cat.product_category_id=p.category_id and h.received_at>=cat._record_start_date and (cat._record_end_date is null or h.received_at<cat._record_end_date)
left join {{ source('silver', 'd_product') }} prod on prod.product_id=p.product_id and h.received_at>=prod._record_start_date and (prod._record_end_date is null or h.received_at<prod._record_end_date)
left join lateral (select min(rate) as rate from {{ source('silver', 'exchange_rate') }} r where r.rate_date=h.received_at and r.from_currency=p.currency_code and r.to_currency='EUR' and r.rate_type='daily' having count(*)=1 and min(rate)>0) fx on true
where l.unit_code=p.unit_code and abs(l.quantity-l.accepted_quantity-l.rejected_quantity)<=0.000001
 and h.organisation_id=p.organisation_id
