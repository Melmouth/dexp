{{ config(alias='d_unit') }}
select * from {{ source('silver', 'd_unit') }}
