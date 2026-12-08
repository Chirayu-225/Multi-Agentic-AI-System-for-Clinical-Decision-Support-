-- Silver entry point: exactly one row per idempotency key (first ingested wins), known versions only,
-- never an erased patient.
with ranked as (
    select *,
           row_number() over (partition by idempotency_key order by ingested_at, event_id) as rn
    from {{ source('raw', 'events') }}
    where {{ not_erased('pseudo_patient_id') }}
)
select event_id, idempotency_key, event_type, schema_version, occurred_at, ingested_at,
       pseudo_patient_id, pseudo_report_id, payload::json as payload
from ranked
where rn = 1 and schema_version = 1
