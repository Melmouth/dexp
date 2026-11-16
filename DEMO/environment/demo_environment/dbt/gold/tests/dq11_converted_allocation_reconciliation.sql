select f.invoice_item_id,'spend' as allocation_type
from {{ ref('f_invoice_item') }} f join {{ ref('f_spend_allocation') }} a using(invoice_item_id)
where f.consolidated group by f.invoice_item_id,f.net_amount_eur
having sum(a.net_amount_eur)<>f.net_amount_eur
union all
select f.invoice_item_id,'coverage' from {{ ref('f_invoice_item') }} f
join {{ ref('f_contract_coverage_allocation') }} a using(invoice_item_id)
where f.consolidated group by f.invoice_item_id,f.net_amount_eur
having sum(a.net_amount_eur)<>f.net_amount_eur
