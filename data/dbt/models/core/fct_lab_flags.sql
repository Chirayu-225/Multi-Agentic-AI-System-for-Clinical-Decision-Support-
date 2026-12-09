-- Feature 2: every standardised result graded against the ICMR range VALID ON ITS REPORT DATE.
-- Range choice mirrors backend/src/flagging/risk_flagging.py:_get_range (checked by a parity test):
--   child (<18) > sex-specific adult > elderly (>=65) > normal/default > widest adult range.
-- Severity mirrors flag_lab_values: critical thresholds, then low/high with a 20 % HIGH/MODERATE split.
with res as (
    select * from {{ ref('fct_lab_results') }}
    where value_std is not null
),
cand as (
    select res.result_id, g.range_id, g.version_id, g.range_key, g.range_min, g.range_max,
           g.critical_low, g.critical_high, g.valid_from,
           case
               when res.age_years < 18 and g.range_key = 'child' then 1
               when res.sex = 'male' and g.range_key = 'adult_male' then 2
               when res.sex = 'female' and g.range_key = 'adult_female' then 2
               when res.age_years >= 65 and g.range_key = 'elderly' then 3
               when g.range_key in ('normal', 'default') then 4
           end as priority
    from res
    join {{ ref('dim_icmr_ranges') }} g
      on g.canonical = res.canonical
     and res.grading_date >= g.valid_from and res.grading_date < g.valid_to
),
widest as (           -- sex unknown and only sex-specific adult ranges: widest adult range
    select result_id, null::varchar as range_id, any_value(version_id) as version_id,
           'adult_widest' as range_key, min(range_min) as range_min, max(range_max) as range_max,
           any_value(critical_low) as critical_low, any_value(critical_high) as critical_high,
           max(valid_from) as valid_from, 5 as priority
    from cand
    where range_key in ('adult_male', 'adult_female')
    group by result_id
),
chosen as (
    select * from (select * from cand where priority is not null union all by name select * from widest)
    qualify row_number() over (partition by result_id order by priority, range_key) = 1
),
graded as (
    select res.*, ch.range_id, ch.version_id, ch.range_key, ch.range_min, ch.range_max,
           ch.critical_low, ch.critical_high, ch.valid_from as range_valid_from,
           case
               when ch.critical_low is not null and res.value_std <= ch.critical_low then 'CRITICAL'
               when ch.critical_high is not null and res.value_std >= ch.critical_high then 'CRITICAL'
               when ch.range_min is not null and res.value_std < ch.range_min then
                   case when (ch.range_min - res.value_std) / nullif(ch.range_min, 0) * 100 > 20
                        then 'HIGH' else 'MODERATE' end
               when ch.range_max is not null and res.value_std > ch.range_max then
                   case when (res.value_std - ch.range_max) / nullif(ch.range_max, 0) * 100 > 20
                        then 'HIGH' else 'MODERATE' end
               else 'NORMAL'
           end as severity,
           case
               when ch.critical_low is not null and res.value_std <= ch.critical_low then 'low'
               when ch.critical_high is not null and res.value_std >= ch.critical_high then 'high'
               when ch.range_min is not null and res.value_std < ch.range_min then 'low'
               when ch.range_max is not null and res.value_std > ch.range_max then 'high'
               else 'normal'
           end as direction
    from res join chosen ch using (result_id)
)
select result_id, pseudo_report_id, pseudo_patient_id, report_date, grading_date, canonical, loinc_code,
       value_std, unit_std, unit_status, review_status, range_id, version_id, range_key, range_valid_from,
       range_min, range_max, critical_low, critical_high, severity, direction, app_severity
from graded
