-- Feature 3: clinician edit rate, rejection rate, verifier failure rate and cost per summarizer
-- prompt version and model. Aggregates only.
select
    summarizer_prompt_version                                          as prompt_version,
    model,
    count(*)                                                           as reports,
    count(*) filter (where first_decision is not null)                 as reviewed,
    count(*) filter (where first_decision = 'approve')                 as approved,
    count(*) filter (where first_decision = 'approve' and edited)      as edited,
    round(count(*) filter (where first_decision = 'approve' and edited)
          / nullif(count(*) filter (where first_decision = 'approve'), 0), 4) as clinician_edit_rate,
    round(avg(edit_ratio) filter (where edited), 4)                    as avg_edit_ratio,
    round(count(*) filter (where first_decision = 'reject')
          / nullif(count(*) filter (where first_decision is not null), 0), 4) as rejection_rate,
    round(count(*) filter (where verifier_failed) / count(*), 4)       as verifier_failure_rate,
    round(avg(cost_usd), 6)                                            as avg_cost_per_report_usd,
    round(sum(cost_usd), 4)                                            as total_cost_usd,
    round(avg(input_tokens + output_tokens), 1)                        as avg_tokens_per_report,
    min(analysed_at)                                                   as first_seen,
    max(analysed_at)                                                   as last_seen
from {{ ref('fct_reports') }}
group by 1, 2
