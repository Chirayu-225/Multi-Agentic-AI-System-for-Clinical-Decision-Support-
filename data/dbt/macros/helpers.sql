{# ISO-8601 text ("2026-01-02T10:00:00.123Z") -> TIMESTAMP (UTC, no zone). NULL if unparseable. #}
{% macro iso_ts(expr) -%}
  try_cast(replace(replace({{ expr }}, 'Z', ''), 'T', ' ') as timestamp)
{%- endmacro %}

{# Unit text -> comparison key: lower case, no spaces, micro sign -> u, mcL / cumm / mm3 -> ul. #}
{% macro unit_key(expr) -%}
  replace(replace(replace(replace(replace(replace(lower(replace(coalesce({{ expr }}, ''), ' ', '')),
    'µ', 'u'), 'μ', 'u'), 'mcl', 'ul'), 'cumm', 'ul'), 'mm3', 'ul'), 'cu.mm', 'ul')
{%- endmacro %}
