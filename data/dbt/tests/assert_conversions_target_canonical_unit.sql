-- Every conversion lands in the unit the LOINC map declares for that test, and is defined once.
select c.canonical, c.from_unit, c.to_unit, m.canonical_unit
from {{ ref('unit_conversions') }} c
join {{ ref('loinc_map') }} m using (canonical)
where c.to_unit <> m.canonical_unit
union all
select canonical, from_unit, null, null
from {{ ref('unit_conversions') }}
group by canonical, from_unit
having count(*) > 1
