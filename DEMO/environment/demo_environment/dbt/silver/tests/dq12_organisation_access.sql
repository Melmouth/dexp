select upn,organisation_id from {{ ref('security_organisation_access') }} a
where upn is null or organisation_id is null
or not exists(select 1 from {{ ref('d_organisation') }} o where o.organisation_id=a.organisation_id)
