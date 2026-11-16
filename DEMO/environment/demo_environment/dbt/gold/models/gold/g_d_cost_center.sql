{{ config(alias='d_cost_center') }}
select * from {{ source('silver', 'd_cost_center') }}
