{{ config(alias='d_country') }}
select * from {{ source('silver', 'd_country') }}
