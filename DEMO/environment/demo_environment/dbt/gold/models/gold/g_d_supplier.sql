{{ config(alias='d_supplier') }}
select * from {{ source('silver', 'd_supplier') }}
