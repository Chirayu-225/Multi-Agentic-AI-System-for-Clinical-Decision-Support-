-- One row per model-call attempt (llm.call v1). Metadata only.
select
    idempotency_key                                          as llm_call_id,
    pseudo_report_id,
    occurred_at                                              as called_at,
    payload ->> '$.data.purpose'                             as purpose,
    coalesce(payload ->> '$.data.model', 'unknown')          as model,
    coalesce(payload ->> '$.data.prompt_version', 'unknown') as prompt_version,
    try_cast(payload ->> '$.data.attempt' as integer)        as attempt,
    payload ->> '$.data.status'                              as status,
    try_cast(payload ->> '$.data.latency_ms' as bigint)      as latency_ms,
    coalesce(try_cast(payload ->> '$.data.input_tokens' as bigint), 0)  as input_tokens,
    coalesce(try_cast(payload ->> '$.data.output_tokens' as bigint), 0) as output_tokens,
    coalesce(try_cast(payload ->> '$.data.cost_usd' as double), 0)      as cost_usd
from {{ ref('stg_events') }}
where event_type = 'llm.call'
