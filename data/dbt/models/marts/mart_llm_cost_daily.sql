-- Feature 3: model calls, tokens, notional cost and latency per day, purpose, model, prompt version.
select
    called_at::date                                       as day,
    purpose,
    model,
    prompt_version,
    count(*)                                              as calls,
    count(*) filter (where status = 'ok')                 as ok_calls,
    count(*) filter (where status <> 'ok')                as failed_calls,
    count(*) filter (where attempt > 1)                   as retry_calls,
    sum(input_tokens)                                     as input_tokens,
    sum(output_tokens)                                    as output_tokens,
    round(sum(cost_usd), 8)                               as cost_usd,
    quantile_cont(latency_ms, 0.5)                        as latency_p50_ms,
    quantile_cont(latency_ms, 0.95)                       as latency_p95_ms
from {{ ref('stg_llm_calls') }}
group by 1, 2, 3, 4
