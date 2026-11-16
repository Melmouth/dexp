{{ config(alias='d_contract') }}
select * from {{ source('silver', 'contract_version') }}
