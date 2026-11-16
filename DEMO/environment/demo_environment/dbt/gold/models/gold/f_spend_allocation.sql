with valid as (
 select a.invoice_item_id from {{ source('silver', 'invoice_accounting_allocation') }} a
 join {{ ref('f_invoice_item') }} f using(invoice_item_id)
 group by a.invoice_item_id having abs(sum(a.net_amount)-max(f.net_amount))<=0.01 and abs(sum(a.share)-1)<=0.000001
 and bool_and(coalesce(a.share>=0 and a.share<=1 and a.net_amount is not null and a.net_amount*f.net_amount>=0,false))
 and bool_and(exists(select 1 from {{ source('silver', 'd_cost_center') }} c where c.cost_center_id=a.cost_center_id and c.organisation_id=f.organisation_id and f.posting_date>=c._record_start_date and (c._record_end_date is null or f.posting_date<c._record_end_date)))
)
select a.invoice_accounting_allocation_id as spend_allocation_id,a.invoice_item_id,f.invoice_id,
 f.posting_date,f.supplier_sk,f.supplier_id,f.supplier_name,f.organisation_sk,f.organisation_id,f.organisation_name,
 f.product_category_sk,f.category_id,f.category_name,f.currency_code,a.cost_center_id,c.cost_center_sk,c.name as cost_center_name,
 a.share,a.net_amount,trunc(a.net_amount*f.exchange_rate,2)
 + case when row_number() over(partition by a.invoice_item_id order by a.invoice_accounting_allocation_id)=1
 then f.net_amount_eur-sum(trunc(a.net_amount*f.exchange_rate,2)) over(partition by a.invoice_item_id)
 else 0 end as net_amount_eur,f.consolidated,a.raw_record_id
from {{ source('silver', 'invoice_accounting_allocation') }} a join valid using(invoice_item_id)
join {{ ref('f_invoice_item') }} f using(invoice_item_id)
join {{ source('silver', 'd_cost_center') }} c on c.cost_center_id=a.cost_center_id
and f.posting_date>=c._record_start_date and (c._record_end_date is null or f.posting_date<c._record_end_date)

where c.organisation_id=f.organisation_id
