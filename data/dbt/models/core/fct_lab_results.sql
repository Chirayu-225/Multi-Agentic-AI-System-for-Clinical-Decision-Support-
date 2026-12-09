-- Feature 1: one row per test per report, mapped to LOINC and converted to one unit per test.
-- unit_status: native | converted | unconvertible | missing_unit | unmapped | no_value
select
    l.result_id,
    l.pseudo_report_id,
    l.pseudo_patient_id,
    l.result_index,
    r.report_date,
    r.grading_date,
    r.sex,
    r.age_years,
    r.review_status,
    l.test_name,
    l.canonical,
    m.loinc_code,
    m.loinc_name,
    m.loinc_code is not null                                   as is_mapped,
    l.value_raw,
    l.unit_raw,
    l.unit_key,
    case
        when l.value_raw is null or m.loinc_code is null then null
        when l.unit_key = m.canonical_unit then l.value_raw
        when c.multiplier is not null then round(l.value_raw * c.multiplier + c.add_offset, 4)
    end                                                        as value_std,
    m.display_unit                                             as unit_std,
    case
        when m.loinc_code is null then 'unmapped'
        when l.value_raw is null then 'no_value'
        when l.unit_key = m.canonical_unit then 'native'
        when c.multiplier is not null then 'converted'
        when l.unit_key = '' then 'missing_unit'
        else 'unconvertible'
    end                                                        as unit_status,
    m.plausible_min,
    m.plausible_max,
    l.app_severity
from {{ ref('stg_lab_results') }} l
join {{ ref('fct_reports') }} r using (pseudo_report_id)
left join {{ ref('loinc_map') }} m on m.canonical = l.canonical
left join {{ ref('unit_conversions') }} c on c.canonical = l.canonical and c.from_unit = l.unit_key
