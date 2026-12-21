{{ config(materialized='incremental', unique_key='id', incremental_strategy='merge') }}

select
    id,
    status,
    amount,
    sold_at
from {{ source('raw', 'raw_orders') }}
where id > 0
