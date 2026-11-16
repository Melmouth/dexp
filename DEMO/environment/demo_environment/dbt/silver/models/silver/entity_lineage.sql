select distinct md5(entity_type || ':' || entity_id) as identity_id,raw_record_id,event_id,source from {{ ref('stg_events') }}
