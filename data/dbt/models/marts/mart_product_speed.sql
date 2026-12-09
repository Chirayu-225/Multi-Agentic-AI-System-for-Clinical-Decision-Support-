-- Feature 3: upload-to-approval time (median and p95), pipeline time and review wait.
-- grain = 'week' rows per ISO week, plus one 'all' row (period_start NULL).
with base as (
    select date_trunc('week', analysed_at)::date as period_start, * from {{ ref('fct_reports') }}
),
agg as (
    select grouping(period_start) as is_total, period_start,
           count(*)                                                        as reports,
           count(approved_at)                                              as approvals,
           round(quantile_cont(upload_to_approval_hours, 0.5), 3)          as approval_hours_p50,
           round(quantile_cont(upload_to_approval_hours, 0.95), 3)         as approval_hours_p95,
           round(quantile_cont(upload_to_analysed_seconds, 0.5), 1)        as pipeline_seconds_p50,
           round(quantile_cont(upload_to_analysed_seconds, 0.95), 1)       as pipeline_seconds_p95,
           round(quantile_cont(review_wait_hours, 0.5), 3)                 as review_wait_hours_p50,
           count(*) filter (where review_status = 'pending_review')        as pending_review
    from base
    group by grouping sets ((period_start), ())
)
select case when is_total = 1 then 'all' else 'week' end as grain,
       case when is_total = 1 then null else period_start end as period_start,
       reports, approvals, approval_hours_p50, approval_hours_p95, pipeline_seconds_p50,
       pipeline_seconds_p95, review_wait_hours_p50, pending_review
from agg
