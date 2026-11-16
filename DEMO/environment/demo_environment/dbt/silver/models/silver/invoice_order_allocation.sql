select entity_id as invoice_order_allocation_id,
 (s.payload->>'invoice_item_id')::text as invoice_item_id,
 (s.payload->>'purchase_order_item_id')::text as purchase_order_item_id,
 (s.payload->>'quantity')::numeric(20,6) as quantity,
 (s.payload->>'invoice_amount')::numeric(20,6) as invoice_amount,
 (s.payload->>'order_amount')::numeric(20,6) as order_amount,
 raw_record_id,effective_at,source
from {{ ref('stg_latest') }} s where entity_type='invoice_order_allocation'
