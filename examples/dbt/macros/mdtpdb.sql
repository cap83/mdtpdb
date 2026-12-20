{# MDTPDB compatibility macros for dbt-postgres.

   MDTPDB permanent DML is queued unless the statement ends with WAIT.
   Its queue workers cannot read session TEMP tables, so incremental staging
   uses a normal table in the target schema and drops it with the model hooks.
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
  {{ return('select 1') }}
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
  {{ return('select 1') }}
{% endmacro %}
