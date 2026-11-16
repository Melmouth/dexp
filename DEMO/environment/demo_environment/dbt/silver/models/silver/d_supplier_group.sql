select s.entity_id as supplier_group_id,
 s.version_sk as supplier_group_sk,
 (s.payload->>'name')::text as name,
 s._record_start_date,
 s._record_end_date,
 s.is_deleted,
 s.attributes_hash,
 s.recorded_at,
 s.raw_record_id
from {{ ref('scd_records') }} s where entity_type='supplier_group'
