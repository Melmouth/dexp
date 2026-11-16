select entity_id as contract_item_id,
 (s.payload->>'contract_version_id')::text as contract_version_id,
 (s.payload->>'product_id')::text as product_id,
 (s.payload->>'category_id')::text as category_id,
 (s.payload->>'unit_code')::text as unit_code,
 (s.payload->>'unit_price')::numeric(20,6) as unit_price,
 raw_record_id,effective_at,source
from {{ ref('stg_latest') }} s where entity_type='contract_item'
