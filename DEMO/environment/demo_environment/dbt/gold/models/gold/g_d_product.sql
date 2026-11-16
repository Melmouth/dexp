{{ config(alias='d_product') }}
select * from {{ source('silver', 'd_product') }}
