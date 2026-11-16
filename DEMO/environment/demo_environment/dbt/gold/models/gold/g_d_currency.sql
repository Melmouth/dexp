{{ config(alias='d_currency') }}
select * from {{ source('silver', 'd_currency') }}
