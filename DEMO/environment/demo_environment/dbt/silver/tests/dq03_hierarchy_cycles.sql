with recursive versions as (
 select entity_type,entity_id,effective_at as valid_from,
 coalesce(lead(effective_at) over(partition by entity_type,entity_id order by effective_at),'infinity'::timestamptz) as valid_to,payload
 from (select distinct on(entity_type,entity_id,effective_at) * from {{ ref('stg_events') }}
 where entity_type in ('organisation','product_category') order by entity_type,entity_id,effective_at,raw_record_id desc) x
), edges as (
 select entity_type,entity_id,p.value as parent_id,valid_from,valid_to from versions
 cross join lateral jsonb_each_text(payload) p
 where p.key in ('parent_organisation_id','parent_category_id') and p.value is not null
), walk as (
 select entity_type,entity_id,parent_id,valid_from,valid_to,array[entity_id] as path,parent_id=entity_id as cycle from edges
 union all
 select w.entity_type,w.entity_id,e.parent_id,greatest(w.valid_from,e.valid_from),least(w.valid_to,e.valid_to),w.path||w.parent_id,e.parent_id=any(w.path)
 from walk w join edges e on e.entity_type=w.entity_type and e.entity_id=w.parent_id
 where not w.cycle and greatest(w.valid_from,e.valid_from)<least(w.valid_to,e.valid_to)
)
select * from walk where cycle
