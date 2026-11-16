select entity_id as payment_invoice_allocation_id,
 (s.payload->>'payment_id')::text as payment_id,
 (s.payload->>'invoice_id')::text as invoice_id,
 (s.payload->>'payment_amount')::numeric(20,6) as payment_amount,
 (s.payload->>'invoice_amount')::numeric(20,6) as invoice_amount,
 (s.payload->>'allocated_at')::date as allocated_at,
 raw_record_id,effective_at,source
from {{ ref('stg_latest') }} s where entity_type='payment_invoice_allocation'
