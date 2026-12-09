-- Feature 5: baseline features per (report, test) built from the patient's PAST visits only.
-- "Past" = strictly earlier report date (a same-day report is the same visit and is excluded);
-- rejected reports never count as history (the app drops them from trends too).
-- baseline_* use only past visits; deviation_* compare THIS visit's value to that baseline.
-- Not exported to the dashboard: it carries pseudonymous patient ids.
with v as (
    select pseudo_patient_id, pseudo_report_id, canonical, grading_date as visit_date,
           value_std, review_status
    from {{ ref('fct_lab_results') }}
    where value_std is not null and is_mapped
    qualify row_number() over (partition by pseudo_report_id, canonical order by result_index) = 1
),
past as (
    select cur.pseudo_report_id, cur.canonical,
           count(p.value_std)                              as baseline_visits,
           avg(p.value_std)                                as baseline_mean,
           stddev_samp(p.value_std)                        as baseline_std,
           min(p.value_std)                                as baseline_min,
           max(p.value_std)                                as baseline_max,
           max(p.visit_date)                               as last_prior_visit_date,
           arg_max(p.value_std, p.visit_date)              as last_prior_value
    from v cur
    left join v p
      on p.pseudo_patient_id = cur.pseudo_patient_id
     and p.canonical = cur.canonical
     and p.visit_date < cur.visit_date
     and p.review_status <> 'rejected'
    group by cur.pseudo_report_id, cur.canonical
)
select
    v.pseudo_report_id || ':' || v.canonical                         as feature_id,
    v.pseudo_patient_id, v.pseudo_report_id, v.canonical, v.visit_date, v.value_std,
    p.baseline_visits, round(p.baseline_mean, 4) as baseline_mean, round(p.baseline_std, 4) as baseline_std,
    p.baseline_min, p.baseline_max, p.last_prior_visit_date, p.last_prior_value,
    date_diff('day', p.last_prior_visit_date, v.visit_date)          as days_since_last_visit,
    case when p.baseline_visits >= 3 and p.baseline_std > 0
         then round((v.value_std - p.baseline_mean) / p.baseline_std, 4) end as deviation_z,
    case when p.last_prior_value is not null and p.last_prior_value <> 0
         then round((v.value_std - p.last_prior_value) / p.last_prior_value, 4) end as deviation_pct_vs_last,
    coalesce(p.baseline_visits >= 3 and p.baseline_std > 0
             and abs((v.value_std - p.baseline_mean) / p.baseline_std) >= 2, false) as deviation_flag
from v join past p using (pseudo_report_id, canonical)
