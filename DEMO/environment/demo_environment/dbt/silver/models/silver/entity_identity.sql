select distinct entity_type,entity_id,md5(entity_type || ':' || entity_id) as identity_id from {{ ref('stg_events') }}
