select s.entity_id as user_id,
 s.version_sk as user_sk,
 (s.payload->>'name')::text as name,
 (s.payload->>'organisation_id')::text as organisation_id,
 (s.payload->>'upn')::text as upn,
 (select p.version_sk from {{ ref('scd_records') }} p where p.entity_type='organisation' and p.entity_id=s.payload->>'organisation_id' and p._record_start_date<=s._record_start_date and (p._record_end_date is null or p._record_end_date>s._record_start_date)) as organisation_sk,
 s._record_start_date,
 s._record_end_date,
 s.is_deleted,
 s.attributes_hash,
 s.recorded_at,
 s.raw_record_id
from {{ ref('scd_records') }} s where entity_type='user'
