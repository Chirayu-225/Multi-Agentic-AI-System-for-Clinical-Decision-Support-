-- Unit logic: standardised rows have a value and the test's unit; nothing else has a value_std.
select result_id, canonical, unit_raw, unit_status, value_raw, value_std
from {{ ref('fct_lab_results') }}
where (unit_status in ('native', 'converted') and (value_std is null or unit_std is null))
   or (unit_status not in ('native', 'converted') and value_std is not null)
