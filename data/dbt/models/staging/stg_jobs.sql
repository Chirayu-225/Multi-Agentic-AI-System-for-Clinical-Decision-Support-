-- One row per finished upload job (job.finished v1). failed = a dead job (all attempts used).
select
    idempotency_key                                      as job_event_id,
    pseudo_report_id                                     as pseudo_job_id,
    payload ->> '$.data.status'                          as status,
    try_cast(payload ->> '$.data.attempts' as integer)   as attempts,
    try_cast(payload ->> '$.data.max_attempts' as integer) as max_attempts,
    {{ iso_ts("payload ->> '$.data.created_at'") }}      as created_at,
    {{ iso_ts("payload ->> '$.data.finished_at'") }}     as finished_at
from {{ ref('stg_events') }}
where event_type = 'job.finished'
