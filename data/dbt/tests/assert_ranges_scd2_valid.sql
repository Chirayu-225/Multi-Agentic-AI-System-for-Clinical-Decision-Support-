-- SCD2 integrity: intervals are non-empty, never overlap for the same (test, range key), and every
-- key has at most one open (current) row.
with r as (select * from {{ ref('dim_icmr_ranges') }})
select a.range_id, 'overlap' as problem
from r a join r b
  on a.canonical = b.canonical and a.range_key = b.range_key and a.range_id < b.range_id
 and a.valid_from < b.valid_to and b.valid_from < a.valid_to
union all
select range_id, 'empty interval' from r where valid_from >= valid_to
union all
select canonical || ':' || range_key, 'several current rows' from r
where is_current group by canonical, range_key having count(*) > 1
