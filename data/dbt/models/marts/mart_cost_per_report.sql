-- Feature 3: cost and tokens per report, by month and prompt version.
select
    date_trunc('month', analysed_at)::date               as month,
    summarizer_prompt_version                            as prompt_version,
    count(*)                                             as reports,
    round(avg(cost_usd), 6)                              as avg_cost_usd,
    round(quantile_cont(cost_usd, 0.5), 6)               as median_cost_usd,
    round(quantile_cont(cost_usd, 0.95), 6)              as p95_cost_usd,
    round(avg(input_tokens), 1)                          as avg_input_tokens,
    round(avg(output_tokens), 1)                         as avg_output_tokens,
    round(avg(llm_calls), 2)                             as avg_llm_calls
from {{ ref('fct_reports') }}
group by 1, 2
