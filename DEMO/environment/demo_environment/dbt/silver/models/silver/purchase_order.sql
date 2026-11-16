select entity_id as purchase_order_id,
 (s.payload->>'supplier_id')::text as supplier_id,
 (s.payload->>'organisation_id')::text as organisation_id,
 (s.payload->>'user_id')::text as user_id,
 (s.payload->>'establishment_id')::text as establishment_id,
 (s.payload->>'currency_code')::text as currency_code,
 (s.payload->>'ordered_at')::date as ordered_at,
 (s.payload->>'status')::text as status,
 (s.payload->>'number')::text as number,
 raw_record_id,effective_at,source
from {{ ref('stg_latest') }} s where entity_type='purchase_order'
