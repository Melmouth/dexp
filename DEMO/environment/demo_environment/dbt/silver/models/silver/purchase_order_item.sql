select entity_id as purchase_order_item_id,
 (s.payload->>'purchase_order_id')::text as purchase_order_id,
 (s.payload->>'product_id')::text as product_id,
 (s.payload->>'category_id')::text as category_id,
 (s.payload->>'contract_item_id')::text as contract_item_id,
 (s.payload->>'unit_code')::text as unit_code,
 (s.payload->>'quantity')::numeric(20,6) as quantity,
 coalesce((s.payload->>'cancelled_quantity')::numeric(20,6),0) as cancelled_quantity,
 (s.payload->>'unit_price')::numeric(20,6) as unit_price,
 (s.payload->>'net_amount')::numeric(20,6) as net_amount,
 raw_record_id,effective_at,source
from {{ ref('stg_latest') }} s where entity_type='purchase_order_item'
