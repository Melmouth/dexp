select entity_id as goods_receipt_id,
 (s.payload->>'organisation_id')::text as organisation_id,
 (s.payload->>'received_at')::date as received_at,
 (s.payload->>'number')::text as number,
 raw_record_id,effective_at,source
from {{ ref('stg_latest') }} s where entity_type='goods_receipt'
