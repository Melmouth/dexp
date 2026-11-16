{{ config(alias='security_organisation_access') }}
select * from {{ source('silver', 'security_organisation_access') }}
