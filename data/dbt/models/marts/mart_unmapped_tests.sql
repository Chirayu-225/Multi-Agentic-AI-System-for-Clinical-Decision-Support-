-- How much of the data has no LOINC mapping: counts and share only, one row. No test names: events
-- carry unknown names as "UNMAPPED" (see backend/src/jobs/analytics_events.py).
select count(*)                                                          as results,
       count(*) filter (where not is_mapped)                             as unmapped_results,
       round(count(*) filter (where not is_mapped) / nullif(count(*), 0), 4) as unmapped_share,
       count(distinct pseudo_report_id) filter (where not is_mapped)     as reports_with_unmapped
from {{ ref('fct_lab_results') }}
