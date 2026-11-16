with totals as (select invoice_id,sum(gross_amount) as gross_amount from {{ ref('f_invoice_item') }} group by invoice_id),
 invoice_allocated as (select invoice_id,sum(invoice_amount) as amount from {{ source('silver', 'payment_invoice_allocation') }} group by invoice_id),
 credit_allocated as (select invoice_id,sum(amount) as amount from {{ source('silver', 'credit_note_allocation') }} group by invoice_id),
 payment_allocated as (select payment_id,sum(payment_amount) as amount from {{ source('silver', 'payment_invoice_allocation') }} group by payment_id)
select a.payment_invoice_allocation_id as payment_allocation_id,a.payment_id,a.invoice_id,a.allocated_at,p.paid_at,
 i.supplier_id,s.name as supplier_name,s.supplier_sk,p.organisation_id,o.name as organisation_name,o.organisation_sk,
 p.currency_code as payment_currency_code,i.currency_code as invoice_currency_code,
 a.payment_amount,a.invoice_amount,
 round(a.payment_amount*case when p.currency_code='EUR' then 1 else fx.rate end,2) as payment_amount_eur,
 case when p.currency_code='EUR' then 1 else fx.rate end is not null as consolidated,a.raw_record_id
from {{ source('silver', 'payment_invoice_allocation') }} a join {{ source('silver', 'payment') }} p using(payment_id)
join {{ source('silver', 'invoice') }} i using(invoice_id) join totals t using(invoice_id)
join invoice_allocated ia using(invoice_id) left join credit_allocated ca using(invoice_id)
join payment_allocated pa using(payment_id)
join {{ source('silver', 'd_supplier') }} s on s.supplier_id=i.supplier_id and p.paid_at>=s._record_start_date and (s._record_end_date is null or p.paid_at<s._record_end_date)
join {{ source('silver', 'd_organisation') }} o on o.organisation_id=p.organisation_id and p.paid_at>=o._record_start_date and (o._record_end_date is null or p.paid_at<o._record_end_date)
left join lateral (select min(rate) as rate from {{ source('silver', 'exchange_rate') }} r where r.rate_date=p.paid_at and r.from_currency=p.currency_code and r.to_currency='EUR' and r.rate_type='daily' having count(*)=1 and min(rate)>0) fx on true
where abs(pa.amount)<=abs(p.amount)+0.01 and abs(ia.amount+coalesce(ca.amount,0))<=abs(t.gross_amount)+0.01
and p.organisation_id=i.organisation_id and p.company_id=s.company_id
