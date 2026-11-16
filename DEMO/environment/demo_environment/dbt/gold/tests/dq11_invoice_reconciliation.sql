select f.invoice_item_id from {{ ref('f_invoice_item') }} f join {{ source('silver', 'invoice_item') }} s using(invoice_item_id)
where f.net_amount<>s.net_amount or f.gross_amount<>s.gross_amount or abs(f.net_amount+f.tax_amount-f.gross_amount)>0.01
