with recursive at_date as (
 select distinct on(entity_type,entity_id,effective_at) *,md5((payload - 'recorded_at' - 'collected_at' - 'raw_record_id')::text) as attributes_hash
 from {{ ref('stg_events') }}
 where entity_type in ('supplier_group','company','establishment','supplier','organisation','user','product_category','product','cost_center','contract_version')
 order by entity_type,entity_id,effective_at,raw_record_id desc
), changed as (
 select *,lag(attributes_hash) over(partition by entity_type,entity_id order by effective_at) as previous_hash from at_date
), own_versions as (
 select *,lead(effective_at) over(partition by entity_type,entity_id order by effective_at) as own_end
 from changed where previous_hash is distinct from attributes_hash
), edges as (
 select distinct entity_type,entity_id,parent.value as parent_id,
 case parent.key when 'supplier_group_id' then 'supplier_group' when 'company_id' then 'company'
 when 'establishment_id' then 'establishment' when 'organisation_id' then 'organisation'
 when 'parent_organisation_id' then 'organisation' when 'parent_category_id' then 'product_category'
 when 'product_category_id' then 'product_category' end as parent_type,
 effective_at as edge_start,coalesce(own_end,'infinity'::timestamptz) as edge_end
 from own_versions cross join lateral jsonb_each_text(payload) parent
 where parent.key in ('supplier_group_id','company_id','establishment_id','organisation_id','parent_organisation_id','parent_category_id','product_category_id')
 and parent.value is not null
), ancestors as (
 select entity_type,entity_id,parent_type,parent_id,edge_start,edge_end,
 ARRAY[entity_type||':'||entity_id,parent_type||':'||parent_id] as path
 from edges where entity_type||':'||entity_id<>parent_type||':'||parent_id
 union all
 select a.entity_type,a.entity_id,e.parent_type,e.parent_id,greatest(a.edge_start,e.edge_start),least(a.edge_end,e.edge_end),a.path || (e.parent_type||':'||e.parent_id)
 from ancestors a join edges e on e.entity_type=a.parent_type and e.entity_id=a.parent_id
 where not (e.parent_type||':'||e.parent_id)=any(a.path)
 and greatest(a.edge_start,e.edge_start)<least(a.edge_end,e.edge_end)
), boundaries as (
 select entity_type,entity_id,effective_at as boundary from own_versions
 union
 select a.entity_type,a.entity_id,p.effective_at from ancestors a
 join own_versions p on p.entity_type=a.parent_type and p.entity_id=a.parent_id
 where p.effective_at>=a.edge_start and p.effective_at<a.edge_end
), expanded as (
 select v.*,b.boundary
 from own_versions v join boundaries b using(entity_type,entity_id)
 where b.boundary>=v.effective_at and (v.own_end is null or b.boundary<v.own_end)
)
select md5(entity_type || ':' || entity_id || ':' || boundary::text) as version_sk,
 entity_type,entity_id,payload,attributes_hash,raw_record_id,collected_at as recorded_at,
 boundary as _record_start_date,
 lead(boundary) over(partition by entity_type,entity_id order by boundary) as _record_end_date,
 coalesce((payload->>'is_deleted')::boolean,false) as is_deleted
from expanded
