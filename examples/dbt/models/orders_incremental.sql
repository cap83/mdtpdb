{{ config(
    materialized='incremental',
    unique_key='id',
    pre_hook="drop table if exists {{ this.schema }}.{{ this.identifier }}__dbt_tmp",
    post_hook="drop table if exists {{ this.schema }}.{{ this.identifier }}__dbt_tmp"
) }}

select
    id,
    status,
    amount,
    sold_at
from {{ source('raw', 'raw_orders') }}
where id > 0
