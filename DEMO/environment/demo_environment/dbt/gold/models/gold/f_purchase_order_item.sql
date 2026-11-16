select l.purchase_order_item_id,l.purchase_order_id,h.number,h.ordered_at,h.status,h.currency_code,
 {{ fact_dimensions() }},h.user_id,buyer.user_sk,buyer.name as buyer_name,
 buyer.organisation_id as buyer_organisation_id,buyer.organisation_sk as buyer_organisation_sk,buyer_org.name as buyer_organisation_name,
 h.establishment_id,l.unit_code,
 l.quantity,l.cancelled_quantity,l.unit_price,l.net_amount,l.contract_item_id,
 {{ rate('h') }} as exchange_rate,
 round(l.net_amount * {{ rate('h') }},2) as net_amount_eur,
 {{ rate('h') }} is not null as consolidated,l.raw_record_id
from {{ source('silver', 'purchase_order_item') }} l join {{ source('silver', 'purchase_order') }} h using(purchase_order_id)
{{ dimension_joins('h','l','h.ordered_at') }}
join {{ source('silver', 'd_user') }} buyer on buyer.user_id=h.user_id and h.ordered_at>=buyer._record_start_date and (buyer._record_end_date is null or h.ordered_at<buyer._record_end_date) and not buyer.is_deleted
join {{ source('silver', 'd_organisation') }} buyer_org on buyer_org.organisation_sk=buyer.organisation_sk and not buyer_org.is_deleted
where l.quantity>=0 and l.cancelled_quantity>=0 and l.cancelled_quantity<=l.quantity
 and h.currency_code is not null and l.net_amount is not null

 and (h.establishment_id is null or establishment.company_id=company.company_id)
