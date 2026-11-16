select entity_id as goods_receipt_item_id,
 (s.payload->>'goods_receipt_id')::text as goods_receipt_id,
 (s.payload->>'purchase_order_item_id')::text as purchase_order_item_id,
 (s.payload->>'quantity')::numeric(20,6) as quantity,
 (s.payload->>'accepted_quantity')::numeric(20,6) as accepted_quantity,
 coalesce((s.payload->>'rejected_quantity')::numeric(20,6),0) as rejected_quantity,
 (s.payload->>'unit_code')::text as unit_code,
 raw_record_id,effective_at,source
from {{ ref('stg_latest') }} s where entity_type='goods_receipt_item'
