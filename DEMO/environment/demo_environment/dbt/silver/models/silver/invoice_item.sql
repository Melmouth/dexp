select entity_id as invoice_item_id,
 (s.payload->>'invoice_id')::text as invoice_id,
 (s.payload->>'product_id')::text as product_id,
 (s.payload->>'category_id')::text as category_id,
 (s.payload->>'unit_code')::text as unit_code,
 (s.payload->>'quantity')::numeric(20,6) as quantity,
 (s.payload->>'net_amount')::numeric(20,6) as net_amount,
 (s.payload->>'tax_amount')::numeric(20,6) as tax_amount,
 (s.payload->>'gross_amount')::numeric(20,6) as gross_amount,
 raw_record_id,effective_at,source
from {{ ref('stg_latest') }} s where entity_type='invoice_item'
