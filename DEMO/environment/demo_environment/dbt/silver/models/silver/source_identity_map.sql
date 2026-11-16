select distinct source,entity_type,entity_id as source_key,md5(entity_type || ':' || entity_id) as identity_id from {{ ref('stg_events') }}
