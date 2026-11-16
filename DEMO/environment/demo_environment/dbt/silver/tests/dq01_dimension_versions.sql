select entity_type,entity_id from {{ ref('scd_records') }}
group by entity_type,entity_id having count(*) filter(where _record_end_date is null)<>1
union all
select entity_type,entity_id from {{ ref('scd_records') }} where _record_start_date>=_record_end_date
