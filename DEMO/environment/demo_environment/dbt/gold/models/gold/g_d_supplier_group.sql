{{ config(alias='d_supplier_group') }}
select * from {{ source('silver', 'd_supplier_group') }}
