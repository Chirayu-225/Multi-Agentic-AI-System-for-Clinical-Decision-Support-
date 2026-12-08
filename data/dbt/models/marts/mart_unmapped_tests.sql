-- Test names with no LOINC mapping: the to-do list for the lookup table. Names seen fewer than
-- twice are suppressed (they are the most likely to be OCR noise or free text).
select canonical as test_name_normalised,
       count(*) as results,
       count(distinct pseudo_report_id) as reports,
       min(grading_date) as first_seen,
       max(grading_date) as last_seen
from {{ ref('fct_lab_results') }}
where not is_mapped and canonical <> ''
group by 1
having count(*) >= 2
