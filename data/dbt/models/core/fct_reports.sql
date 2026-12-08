-- One row per analysed report: review outcome, timings, cost. Pseudonymous ids only.
with reviews as (
    select pseudo_report_id,
           arg_min(decision, decided_at)                          as first_decision,
           min(decided_at)                                        as first_decided_at,
           min(decided_at) filter (where new_status = 'approved') as approved_at,
           arg_max(new_status, decided_at)                        as latest_status,
           bool_or(edited)                                        as edited,
           max(edit_ratio) filter (where edited)                  as edit_ratio
    from {{ ref('stg_reviews') }}
    group by pseudo_report_id
),
calls as (
    select pseudo_report_id,
           count(*)                                     as llm_calls,
           count(*) filter (where status <> 'ok')       as failed_llm_calls,
           count(*) filter (where attempt > 1)          as retried_llm_calls,
           sum(input_tokens)                            as input_tokens,
           sum(output_tokens)                           as output_tokens,
           sum(cost_usd)                                as cost_usd
    from {{ ref('stg_llm_calls') }}
    group by pseudo_report_id
)
select
    r.pseudo_report_id,
    r.pseudo_patient_id,
    r.report_date,
    coalesce(r.report_date, r.analysed_at::date)               as grading_date,
    r.uploaded_at,
    r.analysed_at,
    coalesce(r.model, 'unknown')                               as model,
    coalesce(r.summarizer_prompt_version, 'unknown')           as summarizer_prompt_version,
    r.verifier_failed,
    r.verifier_corrected,
    r.has_critical,
    r.grounding_warnings,
    r.sex,
    r.age_years,
    coalesce(v.latest_status, 'pending_review')                as review_status,
    v.first_decision,
    v.first_decided_at,
    v.approved_at,
    coalesce(v.edited, false)                                  as edited,
    v.edit_ratio,
    date_diff('second', r.uploaded_at, r.analysed_at)          as upload_to_analysed_seconds,
    date_diff('second', r.uploaded_at, v.approved_at) / 3600.0 as upload_to_approval_hours,
    date_diff('second', r.analysed_at, v.first_decided_at) / 3600.0 as review_wait_hours,
    coalesce(c.llm_calls, 0)                                   as llm_calls,
    coalesce(c.failed_llm_calls, 0)                            as failed_llm_calls,
    coalesce(c.retried_llm_calls, 0)                           as retried_llm_calls,
    coalesce(c.input_tokens, 0)                                as input_tokens,
    coalesce(c.output_tokens, 0)                               as output_tokens,
    coalesce(c.cost_usd, 0)                                    as cost_usd
from {{ ref('stg_reports') }} r
left join reviews v using (pseudo_report_id)
left join calls c using (pseudo_report_id)
