-- One row per review decision (review.decided v1). A report can be approved and later rejected.
select
    idempotency_key                                         as review_id,
    pseudo_report_id,
    pseudo_patient_id,
    {{ iso_ts("payload ->> '$.data.decided_at'") }}         as decided_at,
    payload ->> '$.data.decision'                           as decision,
    payload ->> '$.data.previous_status'                    as previous_status,
    payload ->> '$.data.new_status'                         as new_status,
    payload ->> '$.data.reviewer'                           as reviewer,
    coalesce(try_cast(payload ->> '$.data.edited' as boolean), false) as edited,
    try_cast(payload ->> '$.data.edit_ratio' as double)     as edit_ratio,
    try_cast(payload ->> '$.data.edit_words_changed' as integer) as edit_words_changed,
    coalesce(try_cast(payload ->> '$.data.warnings_count' as integer), 0) as warnings_count
from {{ ref('stg_events') }}
where event_type = 'review.decided'
