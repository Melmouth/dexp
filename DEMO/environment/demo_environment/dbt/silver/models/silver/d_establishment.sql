select s.entity_id as establishment_id,
 s.version_sk as establishment_sk,
 (s.payload->>'name')::text as name,
 (s.payload->>'company_id')::text as company_id,
 (s.payload->>'country_code')::text as country_code,
 (select p.version_sk from {{ ref('scd_records') }} p where p.entity_type='company' and p.entity_id=s.payload->>'company_id' and p._record_start_date<=s._record_start_date and (p._record_end_date is null or p._record_end_date>s._record_start_date)) as company_sk,
 s._record_start_date,
 s._record_end_date,
 s.is_deleted,
 s.attributes_hash,
 s.recorded_at,
 s.raw_record_id
from {{ ref('scd_records') }} s where entity_type='establishment'
