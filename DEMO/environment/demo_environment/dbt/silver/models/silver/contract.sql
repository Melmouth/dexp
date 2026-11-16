select entity_id as contract_id,
 (s.payload->>'name')::text as name,
 raw_record_id,effective_at,source
from {{ ref('stg_latest') }} s where entity_type='contract'
