-- One row per analysed report (report.analysed v1).
select
    pseudo_report_id,
    pseudo_patient_id,
    occurred_at                                                     as analysed_at,
    try_cast(nullif(payload ->> '$.data.report_date', '') as date)  as report_date,
    {{ iso_ts("payload ->> '$.data.uploaded_at'") }}                as uploaded_at,
    payload ->> '$.data.patient.sex'                                as sex,
    try_cast(payload ->> '$.data.patient.age_years' as integer)     as age_years,
    coalesce(try_cast(payload ->> '$.data.has_critical' as boolean), false) as has_critical,
    coalesce(try_cast(payload ->> '$.data.verification.clinical_unverified' as boolean), false)
      or coalesce(try_cast(payload ->> '$.data.verification.patient_unverified' as boolean), false)
                                                                    as verifier_failed,
    coalesce(try_cast(payload ->> '$.data.verification.clinical_corrected' as boolean), false)
      or coalesce(try_cast(payload ->> '$.data.verification.patient_corrected' as boolean), false)
                                                                    as verifier_corrected,
    coalesce(try_cast(payload ->> '$.data.grounding_warnings' as integer), 0) as grounding_warnings,
    payload ->> '$.data.source_type'                                as source_type,
    payload ->> '$.data.run.model'                                  as model,
    payload ->> '$.data.run.prompt_versions.summarizer'             as summarizer_prompt_version,
    try_cast(payload ->> '$.data.run.duration_ms' as bigint)        as pipeline_duration_ms,
    json_extract(payload, '$.data.results[*]')                      as results
from {{ ref('stg_events') }}
where event_type = 'report.analysed'
