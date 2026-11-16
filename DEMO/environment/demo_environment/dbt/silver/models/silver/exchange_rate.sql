select entity_id as exchange_rate_id,
 (s.payload->>'rate_date')::date as rate_date,
 (s.payload->>'from_currency')::text as from_currency,
 (s.payload->>'to_currency')::text as to_currency,
 (s.payload->>'rate')::numeric(20,10) as rate,
 (s.payload->>'rate_type')::text as rate_type,
 (s.payload->>'rate_source')::text as rate_source,
 raw_record_id,effective_at,source
from {{ ref('stg_latest') }} s where entity_type='exchange_rate'
