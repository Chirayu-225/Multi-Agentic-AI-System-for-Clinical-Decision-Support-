-- SCD2 reference ranges: one row per (test, range key, version), valid on [valid_from, valid_to).
select range_id, canonical, range_key, unit, range_min, range_max, critical_low, critical_high,
       source, content_hash, version_id, valid_from, valid_to, is_current
from {{ source('raw', 'icmr_ranges') }}
