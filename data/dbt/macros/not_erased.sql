{# False for rows of an erased patient (suppression list, see medlake/lake.py). #}
{% macro not_erased(column) -%}
  ({{ column }} is null or sha256({{ column }}) not in (select pseudo_hash from {{ source('raw', 'erased_patients') }}))
{%- endmacro %}
