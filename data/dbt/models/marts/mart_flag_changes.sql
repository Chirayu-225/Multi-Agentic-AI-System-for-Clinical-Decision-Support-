-- Feature 2: what each range backfill changed, aggregated (no result or patient ids).
select backfill_id, min(run_at) as run_at, canonical, old_severity, new_severity, count(*) as results
from {{ source('raw', 'flag_changes') }}
where {{ not_erased('pseudo_patient_id') }}
group by backfill_id, canonical, old_severity, new_severity
