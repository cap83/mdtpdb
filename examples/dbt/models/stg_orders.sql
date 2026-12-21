select
    id,
    status,
    amount,
    sold_at
from {{ source('raw', 'raw_orders') }}
where id > 0
