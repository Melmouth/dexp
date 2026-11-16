select a.entity_type,a.entity_id from {{ ref('scd_records') }} a join {{ ref('scd_records') }} b
on a.entity_type=b.entity_type and a.entity_id=b.entity_id and a.version_sk<>b.version_sk
and a._record_start_date<coalesce(b._record_end_date,'infinity'::timestamptz)
and b._record_start_date<coalesce(a._record_end_date,'infinity'::timestamptz)
