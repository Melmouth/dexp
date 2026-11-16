select * from {{ source('silver', 'exchange_rate') }}
