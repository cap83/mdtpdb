{# MDTPDB compatibility macros for dbt-postgres.

   MDTPDB permanent DML is queued unless the statement ends with WAIT.
   The seed loader and incremental strategies therefore append WAIT.
   Queue workers cannot read session TEMP tables, so incremental staging uses
   a normal table in the target schema and drops it with the model hooks.
#}

{% macro postgres__make_temp_relation(base_relation, suffix) %}
  {% set temp_identifier = base_relation.identifier ~ suffix %}
  {{ return(base_relation.incorporate(path={"identifier": temp_identifier})) }}
{% endmacro %}


{% macro postgres__create_table_as(temporary, relation, sql) %}
  {%- set sql_header = config.get('sql_header', none) -%}
  {{ sql_header if sql_header is not none }}

  {#- Deliberately ignore `temporary`: MDTPDB DML workers need a catalog table. -#}
  create table {{ relation }}
  as (
    {{ sql }}
  );
{% endmacro %}


{% macro postgres__snapshot_merge_sql(target, source, insert_cols) %}
  {%- set insert_cols_csv = insert_cols | join(', ') -%}
  {%- set columns = config.get("snapshot_table_column_names") or get_snapshot_table_column_names() -%}

  {% set update_sql %}
  update {{ target }}
  set {{ columns.dbt_valid_to }} = DBT_INTERNAL_SOURCE.{{ columns.dbt_valid_to }}
  from {{ source }} as DBT_INTERNAL_SOURCE
  where DBT_INTERNAL_SOURCE.{{ columns.dbt_scd_id }}::text = {{ target }}.{{ columns.dbt_scd_id }}::text
    and DBT_INTERNAL_SOURCE.dbt_change_type::text in ('update'::text, 'delete'::text)
    {% if config.get("dbt_valid_to_current") %}
      and ({{ target }}.{{ columns.dbt_valid_to }} = {{ config.get('dbt_valid_to_current') }} or {{ target }}.{{ columns.dbt_valid_to }} is null)
    {% else %}
      and {{ target }}.{{ columns.dbt_valid_to }} is null
    {% endif %}
  {% endset %}
  {% do run_query(update_sql ~ " WAIT 30") %}

  {% set insert_sql %}
  insert into {{ target }} ({{ insert_cols_csv }})
  select {% for column in insert_cols -%}
      DBT_INTERNAL_SOURCE.{{ column }} {%- if not loop.last %}, {%- endif %}
    {%- endfor %}
  from {{ source }} as DBT_INTERNAL_SOURCE
  where DBT_INTERNAL_SOURCE.dbt_change_type::text = 'insert'::text
  {% endset %}
  {% do run_query(insert_sql ~ " WAIT 30") %}
  {{ return('select 1') }}
{% endmacro %}


{% macro postgres__post_snapshot(staging_relation) %}
  {% do run_query("drop table if exists " ~ staging_relation) %}
{% endmacro %}


{% macro postgres__get_incremental_merge_sql(arg_dict) %}
  {% if not arg_dict["unique_key"] %}
    {{ exceptions.raise_compiler_error("MDTPDB merge alias requires unique_key") }}
  {% endif %}
  {% if config.get("merge_update_columns") or config.get("merge_exclude_columns") %}
    {{ exceptions.raise_compiler_error("MDTPDB merge alias supports full-row delete+insert only; merge_update_columns and merge_exclude_columns require native merge support") }}
  {% endif %}
  {{ return(get_incremental_delete_insert_sql(arg_dict)) }}
{% endmacro %}


{% macro postgres__get_delete_insert_merge_sql(target, source, unique_key, dest_columns, incremental_predicates) %}
  {%- set dest_cols_csv = get_quoted_csv(dest_columns | map(attribute="name")) -%}

  {% if unique_key %}
    {% if unique_key is string %}
      {% set unique_key = [unique_key] %}
    {% endif %}

    {%- set unique_key_str = unique_key|join(', ') -%}

    {% set delete_sql %}
    delete from {{ target }} as DBT_INTERNAL_DEST
    where ({{ unique_key_str }}) in (
        select distinct {{ unique_key_str }}
        from {{ source }} as DBT_INTERNAL_SOURCE
    )
    {%- if incremental_predicates %}
      {% for predicate in incremental_predicates %}
        and {{ predicate }}
      {% endfor %}
    {%- endif %}
    {% endset %}
    {% do run_query(delete_sql ~ " WAIT 30") %}
  {% endif %}

  {% set insert_sql %}
  insert into {{ target }} ({{ dest_cols_csv }})
  (
      select {{ dest_cols_csv }}
      from {{ source }}
  )
  {% endset %}
  {% do run_query(insert_sql ~ " WAIT 30") %}
  {% do run_query("drop table if exists " ~ source) %}
  {{ return('select 1') }}
{% endmacro %}


{% macro postgres__load_csv_rows(model, agate_table) %}
  {% set batch_size = get_batch_size() %}
  {% set cols_sql = get_seed_column_quoted_csv(model, agate_table.column_names) %}
  {% set statements = [] %}

  {% for chunk in agate_table.rows | batch(batch_size) %}
      {% set bindings = [] %}

      {% for row in chunk %}
          {% do bindings.extend(row) %}
      {% endfor %}

      {% set sql %}
          insert into {{ this.render() }} ({{ cols_sql }}) values
          {% for row in chunk -%}
              ({%- for column in agate_table.column_names -%}
                  {{ get_binding_char() }}
                  {%- if not loop.last%},{%- endif %}
              {%- endfor -%})
              {%- if not loop.last%},{%- endif %}
          {%- endfor %}
      {% endset %}

      {% do adapter.add_query(sql ~ " WAIT 30", bindings=bindings, abridge_sql_log=True) %}

      {% if loop.index0 == 0 %}
          {% do statements.append(sql ~ " WAIT 30") %}
      {% endif %}
  {% endfor %}

  {{ return(statements[0]) }}
{% endmacro %}


{% macro postgres__get_incremental_append_sql(arg_dict) %}
  {%- set dest_cols_csv = get_quoted_csv(arg_dict["dest_columns"] | map(attribute="name")) -%}
  {% set insert_sql %}
  insert into {{ arg_dict["target_relation"] }} ({{ dest_cols_csv }})
  (
      select {{ dest_cols_csv }}
      from {{ arg_dict["temp_relation"] }}
  )
  {% endset %}
  {% do run_query(insert_sql ~ " WAIT 30") %}
  {% do run_query("drop table if exists " ~ arg_dict["temp_relation"]) %}
  {{ return('select 1') }}
{% endmacro %}
