select entity_id as invoice_accounting_allocation_id,
 (s.payload->>'invoice_item_id')::text as invoice_item_id,
 (s.payload->>'cost_center_id')::text as cost_center_id,
 (s.payload->>'share')::numeric(20,10) as share,
 (s.payload->>'net_amount')::numeric(20,6) as net_amount,
 raw_record_id,effective_at,source
from {{ ref('stg_latest') }} s where entity_type='invoice_accounting_allocation'
