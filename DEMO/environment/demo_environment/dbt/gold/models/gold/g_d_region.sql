{{ config(alias='d_region') }}
select * from {{ source('silver', 'd_region') }}
