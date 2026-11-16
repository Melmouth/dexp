select entity_id as contract_organisation_id,
 (s.payload->>'contract_version_id')::text as contract_version_id,
 (s.payload->>'organisation_id')::text as organisation_id,
 raw_record_id,effective_at,source
from {{ ref('stg_latest') }} s where entity_type='contract_organisation'
