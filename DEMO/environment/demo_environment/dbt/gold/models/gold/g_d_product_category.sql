{{ config(alias='d_product_category') }}
select * from {{ source('silver', 'd_product_category') }}
