select entity_id as invoice_id,
 (s.payload->>'supplier_id')::text as supplier_id,
 (s.payload->>'organisation_id')::text as organisation_id,
 (s.payload->>'establishment_id')::text as establishment_id,
 (s.payload->>'currency_code')::text as currency_code,
 (s.payload->>'invoice_date')::date as invoice_date,
 (s.payload->>'posting_date')::date as posting_date,
 (s.payload->>'due_date')::date as due_date,
 (s.payload->>'document_type')::text as document_type,
 (s.payload->>'number')::text as number,
 raw_record_id,effective_at,source
from {{ ref('stg_latest') }} s where entity_type='invoice'
