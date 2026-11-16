{{ config(alias='d_user') }}
select * from {{ source('silver', 'd_user') }}
