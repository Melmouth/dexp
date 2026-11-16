select f.invoice_item_id from {{ ref('f_invoice_item') }} f
join {{ ref('f_spend_allocation') }} a using(invoice_item_id)
group by f.invoice_item_id,f.net_amount having abs(sum(a.net_amount)-f.net_amount)>0.01
