select entity_id as credit_note_allocation_id,
 (s.payload->>'credit_invoice_id')::text as credit_invoice_id,
 (s.payload->>'invoice_id')::text as invoice_id,
 (s.payload->>'amount')::numeric(20,6) as amount,
 (s.payload->>'allocated_at')::date as allocated_at,
 raw_record_id,effective_at,source
from {{ ref('stg_latest') }} s where entity_type='credit_note_allocation'
