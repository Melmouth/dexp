select entity_id as purchase_order_accounting_allocation_id,
 (s.payload->>'purchase_order_item_id')::text as purchase_order_item_id,
 (s.payload->>'cost_center_id')::text as cost_center_id,
 (s.payload->>'share')::numeric(20,10) as share,
 (s.payload->>'net_amount')::numeric(20,6) as net_amount,
 raw_record_id,effective_at,source
from {{ ref('stg_latest') }} s where entity_type='purchase_order_accounting_allocation'
