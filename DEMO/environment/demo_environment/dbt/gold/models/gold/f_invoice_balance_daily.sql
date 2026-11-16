{{ config(pre_hook=[
  "create index if not exists ix_payment_invoice_date on {{ ref('f_payment_allocation') }} (invoice_id,allocated_at) include (invoice_amount)",
  "create index if not exists ix_credit_credit_date on {{ source('silver','credit_note_allocation') }} (credit_invoice_id,allocated_at) include (amount)",
  "analyze {{ ref('f_payment_allocation') }}",
  "analyze {{ source('silver','credit_note_allocation') }}",
  "analyze {{ source('silver','exchange_rate') }}"
]) }}
with documents as (
 select invoice_id,min(number) as number,min(posting_date) as posting_date,min(due_date) as due_date,min(document_type) as document_type,
 min(supplier_id) as supplier_id,min(supplier_sk) as supplier_sk,min(supplier_name) as supplier_name,
 min(organisation_id) as organisation_id,min(organisation_sk) as organisation_sk,min(organisation_name) as organisation_name,
 min(currency_code) as currency_code,sum(gross_amount) as gross_amount
 from {{ ref('f_invoice_item') }} group by invoice_id
), valid_credits as (
 select a.* from {{ source('silver', 'credit_note_allocation') }} a
 join documents c on c.invoice_id=a.credit_invoice_id and c.document_type='credit_note'
 join documents i on i.invoice_id=a.invoice_id and i.document_type='invoice'
 where c.organisation_id=i.organisation_id and c.supplier_id=i.supplier_id and c.currency_code=i.currency_code
 and abs((select sum(x.amount) from {{ source('silver', 'credit_note_allocation') }} x where x.credit_invoice_id=a.credit_invoice_id))<=abs(c.gross_amount)+0.01
), balances as (
 select i.*,d.snapshot_date as snapshot_date,coalesce(p.amount,0) as paid_amount,
 coalesce(c.amount,0) as credit_applied_amount,coalesce(u.amount,0) as credit_used_amount,
 i.gross_amount-coalesce(p.amount,0)-coalesce(c.amount,0)+coalesce(u.amount,0) as balance_amount,
 case when i.currency_code='EUR' then 1 else fx.rate end as exchange_rate
 from documents i
 cross join lateral {{ snapshot_dates('i.posting_date') }} d
 left join lateral (select sum(invoice_amount) as amount from {{ ref('f_payment_allocation') }} a where a.invoice_id=i.invoice_id and a.allocated_at<=d.snapshot_date) p on true
 left join lateral (select sum(amount) as amount from valid_credits a where a.invoice_id=i.invoice_id and a.allocated_at<=d.snapshot_date) c on true
 left join lateral (select sum(amount) as amount from valid_credits a where a.credit_invoice_id=i.invoice_id and a.allocated_at<=d.snapshot_date) u on true
 left join lateral (select min(rate) as rate from {{ source('silver', 'exchange_rate') }} r where r.rate_date=d.snapshot_date and r.from_currency=i.currency_code and r.to_currency='EUR' and r.rate_type='daily' having count(*)=1 and min(rate)>0) fx on true
)
select invoice_id||':'||snapshot_date as invoice_balance_daily_id,*,'{{ var("snapshot_grain", "day") }}'::text as snapshot_grain,round(balance_amount*exchange_rate,2) as balance_amount_eur,
 exchange_rate is not null as consolidated,
 case when balance_amount<=0 then 0 else greatest(snapshot_date-due_date,0) end as overdue_days,
 case when balance_amount<0 then 'credit' when balance_amount=0 then 'settled' when snapshot_date<=due_date then 'not_due'
 when snapshot_date-due_date<=30 then '1-30' when snapshot_date-due_date<=60 then '31-60' when snapshot_date-due_date<=90 then '61-90' else '90+' end as aging_bucket
from balances
