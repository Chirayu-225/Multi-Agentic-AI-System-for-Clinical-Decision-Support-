-- Plausibility of standardised values (catches a missing or wrong conversion factor, e.g. glucose
-- still in mmol/L or platelets still in lakhs). WARN, not error: one implausible extracted value
-- (an OCR slip) must not stop the whole build; it shows up on the data-health page instead.
{{ config(severity='warn') }}
select result_id, canonical, unit_raw, unit_status, value_raw, value_std, plausible_min, plausible_max
from {{ ref('fct_lab_results') }}
where value_std is not null and (value_std < plausible_min or value_std > plausible_max)
