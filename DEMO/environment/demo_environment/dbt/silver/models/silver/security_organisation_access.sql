select entity_id as security_organisation_access_id,
 (s.payload->>'upn')::text as upn,
 (s.payload->>'organisation_id')::text as organisation_id,
 raw_record_id,effective_at,source
from {{ ref('stg_latest') }} s where entity_type='security_organisation_access'
