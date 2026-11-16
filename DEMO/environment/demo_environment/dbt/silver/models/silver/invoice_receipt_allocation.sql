select entity_id as invoice_receipt_allocation_id,
 (s.payload->>'invoice_item_id')::text as invoice_item_id,
 (s.payload->>'goods_receipt_item_id')::text as goods_receipt_item_id,
 (s.payload->>'quantity')::numeric(20,6) as quantity,
 (s.payload->>'amount')::numeric(20,6) as amount,
 raw_record_id,effective_at,source
from {{ ref('stg_latest') }} s where entity_type='invoice_receipt_allocation'
