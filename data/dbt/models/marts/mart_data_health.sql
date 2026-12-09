-- Data health, one row: LOINC mapping, unit standardisation, volumes and freshness.
with r as (
    select count(*) as results,
           count(*) filter (where is_mapped) as mapped_results,
           count(*) filter (where unit_status in ('native', 'converted')) as standardised_results,
           count(*) filter (where unit_status = 'converted') as converted_results,
           count(*) filter (where unit_status in ('unconvertible', 'missing_unit')) as unit_problem_results
    from {{ ref('fct_lab_results') }}
),
e as (
    select count(*) as events,
           count(*) filter (where event_type = 'report.analysed') as report_events,
           count(*) filter (where event_type = 'review.decided') as review_events,
           count(*) filter (where event_type = 'llm.call') as llm_call_events,
           count(*) filter (where event_type = 'job.finished') as job_events,
           max(ingested_at) as last_ingested_at,
           max(occurred_at) as last_event_at
    from {{ ref('stg_events') }}
),
raw_e as (select count(*) as raw_events from {{ source('raw', 'events') }}
          where {{ not_erased('pseudo_patient_id') }}),
q as (select count(*) as quarantined_events from {{ source('raw', 'quarantine') }})
select
    r.results, r.mapped_results, r.results - r.mapped_results as unmapped_results,
    round(r.mapped_results / nullif(r.results, 0), 4)            as loinc_mapped_pct,
    r.converted_results, r.unit_problem_results,
    round(r.standardised_results / nullif(r.mapped_results, 0), 4) as unit_standardised_pct,
    e.events, raw_e.raw_events - e.events                          as duplicate_events_dropped,
    e.report_events, e.review_events, e.llm_call_events, e.job_events, q.quarantined_events,
    e.last_ingested_at, e.last_event_at, current_timestamp::timestamp as built_at
from r, e, raw_e, q
