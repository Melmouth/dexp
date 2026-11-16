{{ config(alias='d_company') }}
select * from {{ source('silver', 'd_company') }}
