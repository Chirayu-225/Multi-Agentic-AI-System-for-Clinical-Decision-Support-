-- Flag logic: severity and direction agree with the chosen range and critical thresholds.
select result_id, value_std, range_min, range_max, critical_low, critical_high, severity, direction
from {{ ref('fct_lab_flags') }}
where (severity = 'CRITICAL' and not (
          (critical_low is not null and value_std <= critical_low)
       or (critical_high is not null and value_std >= critical_high)))
   or (severity = 'NORMAL' and (
          (range_min is not null and value_std < range_min)
       or (range_max is not null and value_std > range_max)))
   or (severity in ('HIGH', 'MODERATE') and direction = 'normal')
   or (direction = 'low' and range_min is not null and value_std >= range_min
       and not (critical_low is not null and value_std <= critical_low))
