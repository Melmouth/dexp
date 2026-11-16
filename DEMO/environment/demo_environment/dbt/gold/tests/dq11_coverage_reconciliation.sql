select f.invoice_item_id from {{ ref('f_invoice_item') }} f left join {{ ref('f_contract_coverage_allocation') }} c using(invoice_item_id)
group by f.invoice_item_id,f.net_amount having abs(coalesce(sum(c.net_amount),0)-f.net_amount)>0.01
