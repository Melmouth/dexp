{{ config(alias='d_organisation') }}
select * from {{ source('silver', 'd_organisation') }}
