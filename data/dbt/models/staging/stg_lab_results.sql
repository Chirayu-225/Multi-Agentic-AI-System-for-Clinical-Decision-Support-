-- One row per test per report, as extracted (silver; not yet mapped or converted).
with exploded as (
    select pseudo_report_id, pseudo_patient_id,
           unnest(results)              as res,
           unnest(range(len(results)))  as result_index
    from {{ ref('stg_reports') }}
    where results is not null
)
select
    pseudo_report_id || '#' || lpad(result_index::varchar, 3, '0') as result_id,
    pseudo_report_id,
    pseudo_patient_id,
    result_index,
    res ->> 'test'                                   as test_name,
    lower(trim(coalesce(res ->> 'canonical', '')))   as canonical,
    try_cast(res ->> 'value' as double)              as value_raw,
    coalesce(res ->> 'unit', '')                     as unit_raw,
    {{ unit_key("res ->> 'unit'") }}                 as unit_key,
    upper(res ->> 'app_severity')                    as app_severity,
    res ->> 'app_direction'                          as app_direction
from exploded
