with allocations as (
 select a.invoice_order_allocation_id as coverage_allocation_id,a.invoice_item_id,a.purchase_order_item_id,
 a.invoice_amount as net_amount,a.raw_record_id,
 case when p.purchase_order_item_id is null then 'unresolved'
 when ci.contract_item_id is null then 'off_contract'
 when cv.contract_version_sk is null then 'unresolved'
 when co.contract_organisation_id is not null and cs.contract_supplier_id is not null
 and (cv.valid_from is null or p.ordered_at>=cv.valid_from) and (cv.valid_to is null or p.ordered_at<=cv.valid_to)
 and cv.company_id=f.company_id and cv.currency_code=p.currency_code and ci.unit_code=p.unit_code
 and (ci.category_id is null or ci.category_id=f.category_id) and (ci.product_id is null or ci.product_id=f.product_id)
 then 'under_contract' else 'off_contract' end as coverage_status,
 cv.contract_id,cv.contract_version_sk
 from {{ source('silver', 'invoice_order_allocation') }} a join {{ ref('f_invoice_item') }} f using(invoice_item_id)
 left join {{ ref('f_purchase_order_item') }} p using(purchase_order_item_id)
 left join {{ source('silver', 'contract_item') }} ci using(contract_item_id)
 left join {{ source('silver', 'contract_version') }} cv on cv.contract_version_id=ci.contract_version_id
 and p.ordered_at>=cv._record_start_date and (cv._record_end_date is null or p.ordered_at<cv._record_end_date)
 left join {{ source('silver', 'contract_organisation') }} co on co.contract_version_id=ci.contract_version_id and co.organisation_id=f.organisation_id
 left join {{ source('silver', 'contract_supplier') }} cs on cs.contract_version_id=ci.contract_version_id and cs.supplier_id=f.supplier_id
), valid_lines as (
 select f.invoice_item_id from {{ ref('f_invoice_item') }} f left join allocations a using(invoice_item_id)
 group by f.invoice_item_id having abs(coalesce(sum(a.net_amount),0))<=abs(max(f.net_amount))+0.01
), parts as (
 select a.* from allocations a join valid_lines using(invoice_item_id)
 union all
 select f.invoice_item_id||':residual',f.invoice_item_id,null,
 f.net_amount-coalesce(sum(a.net_amount),0),f.raw_record_id,
 case when count(a.coverage_allocation_id)=0 and exists(select 1 from allocations z where z.invoice_item_id=f.invoice_item_id) then 'unresolved' else 'off_contract' end,
 null,null
 from {{ ref('f_invoice_item') }} f left join (select a.* from allocations a join valid_lines using(invoice_item_id)) a using(invoice_item_id)
 group by f.invoice_item_id,f.net_amount,f.raw_record_id
 having abs(f.net_amount-coalesce(sum(a.net_amount),0))>0.000001 or count(a.coverage_allocation_id)=0
)
select a.*,f.invoice_id,f.posting_date,f.document_type,f.supplier_sk,f.supplier_id,f.supplier_name,
 f.organisation_sk,f.organisation_id,f.organisation_name,f.category_id,f.category_name,f.currency_code,
 trunc(a.net_amount*f.exchange_rate,2)
 + case when row_number() over(partition by a.invoice_item_id order by a.coverage_allocation_id)=1
 then f.net_amount_eur-sum(trunc(a.net_amount*f.exchange_rate,2)) over(partition by a.invoice_item_id)
 else 0 end as net_amount_eur,f.consolidated
from parts a join {{ ref('f_invoice_item') }} f using(invoice_item_id)
