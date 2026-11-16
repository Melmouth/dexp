select s.entity_id as product_id,
 s.version_sk as product_sk,
 (s.payload->>'name')::text as name,
 (s.payload->>'product_category_id')::text as product_category_id,
 (s.payload->>'unit_code')::text as unit_code,
 (select p.version_sk from {{ ref('scd_records') }} p where p.entity_type='product_category' and p.entity_id=s.payload->>'product_category_id' and p._record_start_date<=s._record_start_date and (p._record_end_date is null or p._record_end_date>s._record_start_date)) as product_category_sk,
 s._record_start_date,
 s._record_end_date,
 s.is_deleted,
 s.attributes_hash,
 s.recorded_at,
 s.raw_record_id
from {{ ref('scd_records') }} s where entity_type='product'
