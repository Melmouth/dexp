select s.entity_id as company_id,
 s.version_sk as company_sk,
 (s.payload->>'name')::text as name,
 (s.payload->>'supplier_group_id')::text as supplier_group_id,
 (s.payload->>'country_code')::text as country_code,
 (select p.version_sk from {{ ref('scd_records') }} p where p.entity_type='supplier_group' and p.entity_id=s.payload->>'supplier_group_id' and p._record_start_date<=s._record_start_date and (p._record_end_date is null or p._record_end_date>s._record_start_date)) as supplier_group_sk,
 s._record_start_date,
 s._record_end_date,
 s.is_deleted,
 s.attributes_hash,
 s.recorded_at,
 s.raw_record_id
from {{ ref('scd_records') }} s where entity_type='company'
