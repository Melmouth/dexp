{{ config(alias='invoice_order_allocation') }}
with eligible as (
 select a.* from {{ source('silver', 'invoice_order_allocation') }} a
 join {{ ref('f_invoice_item') }} i using(invoice_item_id)
 join {{ ref('f_purchase_order_item') }} p using(purchase_order_item_id)
 where i.unit_code=p.unit_code
 and i.organisation_id=p.organisation_id and i.supplier_id=p.supplier_id
), invoice_totals as (
 select invoice_item_id,sum(invoice_amount) as invoice_amount from eligible group by 1
), order_totals as (
 select purchase_order_item_id,sum(order_amount) as order_amount,sum(quantity) as quantity from eligible group by 1
)
select a.* from eligible a join invoice_totals it using(invoice_item_id) join order_totals ot using(purchase_order_item_id)
join {{ ref('f_invoice_item') }} i using(invoice_item_id)
join {{ ref('f_purchase_order_item') }} p using(purchase_order_item_id)
where abs(it.invoice_amount)<=abs(i.net_amount)+0.01
and abs(ot.order_amount)<=abs(p.net_amount)+0.01 and abs(ot.quantity)<=abs(p.quantity-p.cancelled_quantity)+0.000001
