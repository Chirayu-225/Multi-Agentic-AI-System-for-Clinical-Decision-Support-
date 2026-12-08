-- Feature 3: upload job retries and dead jobs per day.
select
    finished_at::date                                    as day,
    count(*)                                             as jobs_finished,
    count(*) filter (where status = 'complete')          as completed,
    count(*) filter (where status = 'failed')            as dead_jobs,
    count(*) filter (where attempts > 1)                 as retried_jobs,
    sum(greatest(attempts - 1, 0))                       as retries,
    round(count(*) filter (where attempts > 1) / count(*), 4)       as retry_rate,
    round(count(*) filter (where status = 'failed') / count(*), 4)  as dead_rate
from {{ ref('stg_jobs') }}
group by 1
