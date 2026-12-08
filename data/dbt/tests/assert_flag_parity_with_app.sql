-- The SQL grading reproduces the app's Python grading (risk_flagging.flag_lab_values) wherever the
-- two see the same input: value in the app's own unit and the original range version.
select result_id, canonical, value_std, range_key, severity, app_severity
from {{ ref('fct_lab_flags') }}
where unit_status = 'native'
  and range_valid_from = date '1900-01-01'
  and app_severity is not null
  and severity <> app_severity
