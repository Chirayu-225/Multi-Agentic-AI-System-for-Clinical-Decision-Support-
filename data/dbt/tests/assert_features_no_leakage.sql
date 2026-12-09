-- Feature 5: no baseline feature uses the same or a later visit. Recount the eligible past visits
-- independently and compare.
with v as (
    select pseudo_patient_id, pseudo_report_id, canonical, grading_date, review_status
    from {{ ref('fct_lab_results') }}
    where value_std is not null and is_mapped
    qualify row_number() over (partition by pseudo_report_id, canonical order by result_index) = 1
),
expected as (
    select f.feature_id, count(v.pseudo_report_id) as n
    from {{ ref('patient_features') }} f
    left join v on v.pseudo_patient_id = f.pseudo_patient_id and v.canonical = f.canonical
               and v.grading_date < f.visit_date and v.review_status <> 'rejected'
    group by f.feature_id
)
select f.feature_id, f.visit_date, f.last_prior_visit_date, f.baseline_visits, e.n
from {{ ref('patient_features') }} f join expected e using (feature_id)
where f.last_prior_visit_date >= f.visit_date
   or f.baseline_visits <> e.n
