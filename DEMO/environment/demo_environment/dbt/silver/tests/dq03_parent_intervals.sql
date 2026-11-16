with parents as (
 select c.entity_type,c.entity_id,c.version_sk,c._record_start_date,c._record_end_date,
 p.value as parent_id,
 case p.key when 'supplier_group_id' then 'supplier_group' when 'company_id' then 'company'
 when 'establishment_id' then 'establishment' when 'organisation_id' then 'organisation'
 when 'parent_organisation_id' then 'organisation' when 'parent_category_id' then 'product_category'
 when 'product_category_id' then 'product_category' end as parent_type
 from {{ ref('scd_records') }} c cross join lateral jsonb_each_text(c.payload) p
 where p.key in ('supplier_group_id','company_id','establishment_id','organisation_id','parent_organisation_id','parent_category_id','product_category_id') and p.value is not null
)
select c.entity_type,c.entity_id,c.version_sk,c.parent_type,c.parent_id
from parents c left join {{ ref('scd_records') }} p
on p.entity_type=c.parent_type and p.entity_id=c.parent_id and c._record_start_date>=p._record_start_date
and coalesce(c._record_end_date,'infinity')<=coalesce(p._record_end_date,'infinity')
where p.version_sk is null
