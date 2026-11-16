{% macro dimension_joins(header, item, date_column) %}
 join {{ source('silver', 'd_supplier') }} sup on sup.supplier_id={{ header }}.supplier_id and sup.organisation_id={{ header }}.organisation_id
  and {{ date_column }}>=sup._record_start_date and (sup._record_end_date is null or {{ date_column }}<sup._record_end_date) and not sup.is_deleted
 join {{ source('silver', 'd_organisation') }} org on org.organisation_id={{ header }}.organisation_id
  and {{ date_column }}>=org._record_start_date and (org._record_end_date is null or {{ date_column }}<org._record_end_date) and not org.is_deleted
 left join {{ source('silver', 'd_product_category') }} cat on cat.product_category_id={{ item }}.category_id
  and {{ date_column }}>=cat._record_start_date and (cat._record_end_date is null or {{ date_column }}<cat._record_end_date)
 left join {{ source('silver', 'd_product') }} prod on prod.product_id={{ item }}.product_id
  and {{ date_column }}>=prod._record_start_date and (prod._record_end_date is null or {{ date_column }}<prod._record_end_date)
 left join {{ source('silver', 'd_establishment') }} supplier_establishment on supplier_establishment.establishment_sk=sup.establishment_sk
 join {{ source('silver', 'd_company') }} company on company.company_sk=sup.company_sk and not company.is_deleted and (sup.establishment_id is null or supplier_establishment.company_id=company.company_id)
 join {{ source('silver', 'd_currency') }} curr on curr.currency_code={{ header }}.currency_code
 left join {{ source('silver', 'd_establishment') }} establishment on establishment.establishment_id={{header}}.establishment_id and {{date_column}}>=establishment._record_start_date and (establishment._record_end_date is null or {{date_column}}<establishment._record_end_date)
 left join {{ source('silver', 'd_supplier_group') }} grp on grp.supplier_group_sk=company.supplier_group_sk
 left join lateral (select min(rate) as rate from {{ source('silver', 'exchange_rate') }} r
  where r.rate_date={{ date_column }}::date and r.from_currency={{ header }}.currency_code and r.to_currency='EUR'
  and r.rate_type='daily' having count(*)=1 and min(rate)>0) fx on true
{% endmacro %}
{% macro fact_dimensions() %}
 sup.supplier_sk,sup.supplier_id,sup.name as supplier_name,sup.risk as supplier_risk,
 company.company_sk,company.company_id,company.name as company_name,
 grp.supplier_group_sk,grp.supplier_group_id,grp.name as supplier_group_name,
 org.organisation_sk,org.organisation_id,org.name as organisation_name,
 cat.product_category_sk,cat.product_category_id as category_id,cat.name as category_name,
 prod.product_sk,prod.product_id,prod.name as product_name
{% endmacro %}
{% macro rate(header) %}case when {{header}}.currency_code='EUR' then 1::numeric else fx.rate end{% endmacro %}
