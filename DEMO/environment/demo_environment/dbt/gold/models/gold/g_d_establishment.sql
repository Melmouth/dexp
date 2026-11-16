{{ config(alias='d_establishment') }}
select * from {{ source('silver', 'd_establishment') }}
