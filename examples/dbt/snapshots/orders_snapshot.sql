{% snapshot orders_snapshot %}
{{ config(
    unique_key='id',
    strategy='timestamp',
    updated_at='sold_at',
    pre_hook="drop table if exists {{ this.schema }}.{{ this.identifier }}__dbt_tmp"
) }}

select
    id,
    status,
    amount,
    sold_at
from {{ source('raw', 'raw_orders') }}

{% endsnapshot %}
