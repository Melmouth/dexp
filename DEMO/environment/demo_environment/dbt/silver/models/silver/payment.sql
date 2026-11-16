select entity_id as payment_id,
 (s.payload->>'organisation_id')::text as organisation_id,
 (s.payload->>'company_id')::text as company_id,
 (s.payload->>'currency_code')::text as currency_code,
 (s.payload->>'paid_at')::date as paid_at,
 (s.payload->>'amount')::numeric(20,6) as amount,
 raw_record_id,effective_at,source
from {{ ref('stg_latest') }} s where entity_type='payment'
