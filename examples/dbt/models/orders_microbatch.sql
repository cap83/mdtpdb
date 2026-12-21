{{ config(
    materialized='incremental',
    incremental_strategy='microbatch',
    unique_key='id',
    event_time='sold_at',
    batch_size='month',
    begin='2026-01-01',
    lookback=0,
    pre_hook="drop table if exists {{ this.schema }}.{{ this.identifier }}__dbt_tmp_{{ model.batch.id }}"
) }}

select
    id,
    status,
    amount,
    sold_at
from {{ source('raw', 'raw_orders') }}
where id > 0
