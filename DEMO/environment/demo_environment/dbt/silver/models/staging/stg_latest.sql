select distinct on(entity_type,entity_id) *
from {{ ref('stg_events') }}
order by entity_type,entity_id,effective_at desc,raw_record_id desc
