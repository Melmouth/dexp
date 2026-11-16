with ranked as (
 select *,row_number() over(partition by source,event_id order by raw_record_id desc) as rank
 from {{ source('bronze','raw_api_record') }}
 where effective_at < '{{ var("reporting_date") }}'::date + interval '1 day'
)
select raw_record_id,batch_id,event_id,source,entity_type,entity_id,effective_at,
 payload,collected_at from ranked where rank=1
