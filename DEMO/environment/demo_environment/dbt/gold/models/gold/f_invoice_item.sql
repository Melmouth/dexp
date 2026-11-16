select l.invoice_item_id,l.invoice_id,h.number,h.invoice_date,h.posting_date,h.due_date,h.document_type,h.currency_code,
 {{ fact_dimensions() }},h.establishment_id,l.unit_code,l.quantity,l.net_amount,l.tax_amount,l.gross_amount,
 {{ rate('h') }} as exchange_rate,
 round(l.net_amount * {{ rate('h') }},2) as net_amount_eur,
 round(l.tax_amount * {{ rate('h') }},2) as tax_amount_eur,
 round(l.gross_amount * {{ rate('h') }},2) as gross_amount_eur,
 {{ rate('h') }} is not null as consolidated,l.raw_record_id
from {{ source('silver', 'invoice_item') }} l join {{ source('silver', 'invoice') }} h using(invoice_id)
{{ dimension_joins('h','l','h.posting_date') }}
where abs(l.net_amount+l.tax_amount-l.gross_amount)<=0.01
 and h.currency_code is not null and h.due_date is not null
 and ((h.document_type='credit_note' and l.net_amount<=0 and l.gross_amount<=0)
 or (h.document_type='invoice' and l.net_amount>=0 and l.gross_amount>=0))

 and (h.establishment_id is null or establishment.company_id=company.company_id)
