"""
src/flagging/risk_flagging.py

Multi-layer risk flagging:
  Layer 1 — Rule-based:        lab values vs. ICMR Indian population reference ranges
  Layer 2 — Trend-based:       consistently worsening direction across visits
  Layer 3 — Personal baseline: deviation from THIS patient's own historical
                                mean, independent of the population range —
                                catches drift while still numerically "normal"

Severity levels:
  CRITICAL  — immediate clinical attention required (Layer 1 only — reserved
              for genuine clinical thresholds, never assigned by Layer 3)
  HIGH      — significantly outside normal range / trend / personal baseline
  MODERATE  — borderline, monitor closely
  NORMAL    — within ICMR reference range
"""

import json
import math
import re
import statistics
from datetime import date
from pathlib import Path
from enum import Enum


class Severity(str, Enum):
    CRITICAL = "CRITICAL"
    HIGH     = "HIGH"
    MODERATE = "MODERATE"
    NORMAL   = "NORMAL"


def normalize_severity(value) -> "Severity | None":
    """Read a severity in any form it takes in this codebase: the enum, its value ("CRITICAL"),
    or str(enum) ("Severity.CRITICAL", which is what the tool layer and every stored report hold).
    Returns None for anything else, so the caller has to decide what an unreadable severity means
    instead of it quietly comparing unequal to everything."""
    if isinstance(value, Severity):
        return value
    text = str(value or "").strip().upper()
    if text.startswith("SEVERITY."):
        text = text[len("SEVERITY."):]
    try:
        return Severity(text)
    except ValueError:
        return None


# Load ICMR reference ranges
_REF_PATH = Path(__file__).parent / "icmr_reference_ranges.json"
with open(_REF_PATH) as f:
    REFERENCE_RANGES = json.load(f)

# Every spelling of a lab test name that may be graded against a range. Keys are in the form
# normalise_name() produces. Only the WHOLE name is matched: a name that merely contains "glucose"
# or "hb" is a different test until it is listed here.
LAB_ALIASES = {
    canonical: target
    for target, names in {
        "hemoglobin": (
            "hemoglobin", "haemoglobin", "hb", "hgb", "hemoglobin level", "haemoglobin level",
            "hemoglobin hb", "haemoglobin hb", "total hemoglobin", "hemoglobin estimation", "blood hemoglobin",
        ),
        "hba1c": (
            "hba1c", "hb a1c", "hemoglobin a1c", "haemoglobin a1c",
            "glycated hemoglobin", "glycated haemoglobin", "glycosylated hemoglobin",
            "glycosylated haemoglobin", "glycosylated hb", "glycated hb",
            "glycated hemoglobin hba1c", "glycated haemoglobin hba1c",
            "glycosylated hemoglobin hba1c", "glycosylated haemoglobin hba1c",
        ),
        "glucose_fasting": (
            "glucose fasting", "glucose", "fbs", "fasting glucose", "fasting blood glucose",
            "blood glucose fasting", "fasting blood sugar", "blood sugar fasting",
            "fasting plasma glucose", "plasma glucose fasting", "glucose f", "blood sugar f", "fasting sugar",
            # Sample type not stated: see _SAMPLE_NOT_STATED.
            "blood glucose", "plasma glucose", "serum glucose", "glucose level", "blood glucose level",
        ),
        "glucose_postprandial": (
            "glucose postprandial", "ppbs", "pp glucose", "postprandial glucose", "post prandial glucose",
            "post prandial blood sugar", "postprandial blood sugar", "post prandial blood glucose",
            "postprandial blood glucose", "post prandial plasma glucose", "glucose post prandial",
            "blood sugar post prandial", "blood glucose post prandial", "plasma glucose post prandial",
            "blood sugar postprandial", "postprandial plasma glucose", "glucose pp", "blood sugar pp", "blood glucose pp", "ppg",
        ),
        "creatinine": ("creatinine", "serum creatinine", "s creatinine"),
        "wbc": (
            "wbc", "tlc", "total wbc", "wbc count", "total wbc count", "white blood cells",
            "white blood cell count", "leucocytes", "leukocytes", "leucocyte", "total leucocyte count",
            "total leukocyte count", "total leucocyte count tlc",
            "total leukocyte count tlc", "total wbc count tlc", "leucocyte count", "leukocyte count", "tlc count", "total count",
        ),
        "platelets": ("platelets", "plt", "platelet count", "platelets count", "total platelet count",
                      "platelet", "thrombocytes", "plt count"),
        "sodium": ("sodium", "serum sodium", "na+", "sodium na+"),
        "potassium": ("potassium", "serum potassium", "k+", "potassium k+"),
        "total_bilirubin": (
            "total bilirubin", "bilirubin total", "serum bilirubin total", "serum bilirubin",
            "bilirubin", "t bili",
        ),
        "alt": ("alt", "sgpt", "alanine aminotransferase", "sgpt alt", "alt sgpt"),
        "ast": ("ast", "sgot", "aspartate aminotransferase", "sgot ast", "ast sgot"),
        "tsh": ("tsh", "serum tsh", "thyroid stimulating hormone", "tsh ultrasensitive", "ultrasensitive tsh",
                "ultra sensitive tsh", "tsh ultra sensitive"),
    }.items()
    for canonical in names
}

# "Serum ALT", "S. Sodium", "Creatinine (Serum)", "TSH Level": the usual ways of writing the same test.
# Glucose is deliberately left out: "plasma glucose" does not say whether the sample was fasting.
_SERUM_TESTS = {"creatinine", "sodium", "potassium", "total_bilirubin", "alt", "ast", "tsh"}
for _name, _target in list(LAB_ALIASES.items()):
    if _target.startswith("glucose"):
        continue
    LAB_ALIASES.setdefault(f"{_name} level", _target)
    if _target in _SERUM_TESTS and not _name.startswith(("serum ", "s ")):
        for _form in (f"serum {_name}", f"s {_name}", f"sr {_name}", f"{_name} serum"):
            LAB_ALIASES.setdefault(_form, _target)

# Words that make it a different test from the base name. A name containing one is never graded as a
# base test, even if someone adds it to the table; only the post-prandial spellings are allowed.
_CHANGES_THE_TEST = {"direct", "indirect", "urine", "urinary", "random", "clearance", "egfr",
                     "post", "pp", "postprandial"}

# One part of a unit such as "g/dL", "%", "10^3/uL" or "lakhs/cumm".
_UNIT_PART = re.compile(
    r"(?:x?\s*10\s*[\^*]?\s*\d+|[mcunpkµμ]?(?:g|gm|gms|mol|iu|u|eq|l)|[mgµμ]?g?%|dl|fl|pg|min|hr|"
    r"cu\.?\s?mm|mm3|cells?|lakhs?|millions?|thousands?|thou)"
)


def _is_unit(text: str) -> bool:
    return all(_UNIT_PART.fullmatch(part.strip()) for part in text.split("/"))


# How the lab measured it, e.g. "TSH (CLIA)". Says nothing about which test it is.
_METHOD_WORDS = {"clia", "eclia", "elisa", "ise", "direct ise", "indirect ise", "jaffe", "enzymatic",
                 "photometry", "colorimetric", "ifcc", "hplc", "god pod", "hexokinase", "calculated",
                 "impedance", "kinetic", "diazo", "cyanmethemoglobin"}


# "2 Hr Post Prandial Glucose": the usual timing of the post-prandial test, not part of its name.
_TIMED_PP = re.compile(r"^\s*2\s*-?\s*(?:h|hr|hrs|hour|hours)\b\.?\s*(?=post|pp\b|glucose\s*,\s*(?:post|pp))", re.I)
# "Creatinine, Serum" / "Glucose - Fasting": a qualifier written after the name. Only these words
# move, so nothing else with a comma or dash is rearranged.
_TRAILING_QUALIFIER = re.compile(
    r"^(\s*[A-Za-z][A-Za-z0-9 ()]*?)(?:\s*,\s*|\s+[-–]\s+)"
    r"(serum|plasma|fasting|post[ -]?prandial|pp|random|urine|urinary|total|direct|indirect|ultra[ -]?sensitive)"
    r"(?=\s*(?:$|[:=(*]|[-–]\s|\d)|\s{2,})", re.I)


def reorder_name(text: str) -> str:
    """Put a test name (or a report line starting with one) in "qualifier name" order."""
    return _TRAILING_QUALIFIER.sub(r"\2 \1", _TIMED_PP.sub("", text))


def normalise_name(test_name: str) -> str:
    """The one normalisation of a lab test name, used by the extractor and by _canonical_name:
    lowercase, drop a trailing "*", unit or method in parentheses, strip punctuation ("+" is kept
    for Na+/K+; "%" stays, so a percentage row and a count row keep different names) and collapse spaces and
    underscores. Words that name the test are all kept."""
    name = reorder_name(test_name.replace("_", " ")).lower().rstrip(" *:")
    trailing = re.search(r"\(([^()]*)\)$", name)
    if trailing:
        inside = " ".join(re.sub(r"[-/]", " ", trailing.group(1)).split())
        if trailing.group(1).strip() != "%" and (_is_unit(trailing.group(1).strip()) or inside in _METHOD_WORDS):
            name = name[:trailing.start()]
    name = re.sub(r"[^\w+%]|_", " ", name)
    return " ".join(name.split())


# Graded as fasting glucose because that is the stricter reading, and labelled as an assumption.
_SAMPLE_NOT_STATED = {"glucose", "blood glucose", "plasma glucose", "serum glucose", "glucose level",
                      "blood glucose level"}


def _canonical_name(test_name: str) -> str:
    """Map a raw lab test name to its canonical key, or return the cleaned name unmapped."""
    name = normalise_name(test_name)
    canonical = LAB_ALIASES.get(name.removesuffix(" %"))      # "HbA1c %" is HbA1c
    excluded = _CHANGES_THE_TEST & set(name.split()) and canonical != "glucose_postprandial"
    if canonical is None or excluded:
        return name
    return canonical


def _get_range(canonical: str, gender: str = None, age: float | None = None) -> dict | None:
    """
    Pick the ICMR range for this patient. Returns the range plus a `basis` label that the UI
    and summaries show, so a clinician can see WHICH range a value was judged against.

    Order: child (<18) -> sex-specific adult -> elderly (>=65, when no sex-specific range
    applies) -> the test's single default/normal range. When the test only has
    sex-specific ranges and sex is unknown, the WIDEST adult range is used and labelled as
    such — never silently the first (adult-male) entry, which is what the old lookup did.
    """
    from src.flagging.demographics import normalize_age, normalize_sex, MALE, FEMALE

    if canonical not in REFERENCE_RANGES:
        return None
    ranges = REFERENCE_RANGES[canonical]["ranges"]
    sex = normalize_sex(gender)
    age = normalize_age(age)

    def _with(key, basis):
        return {**ranges[key], "basis": basis}

    if age is not None and age < 18:
        if "child" in ranges:
            return _with("child", "paediatric range")
        child_note = " (no paediatric range on file — verify)"
    else:
        child_note = ""

    sex_key = {MALE: "adult_male", FEMALE: "adult_female"}.get(sex)
    if sex_key and sex_key in ranges:
        return _with(sex_key, f"adult {sex} range{child_note}")

    if age is not None and age >= 65 and "elderly" in ranges:
        return _with("elderly", "elderly range")

    for key in ("normal", "default"):
        if key in ranges:
            return _with(key, f"standard range{child_note}")

    adult = [ranges[k] for k in ("adult_male", "adult_female") if k in ranges]
    if adult:
        return {
            "min": min(r["min"] for r in adult),
            "max": max(r["max"] for r in adult),
            "basis": "sex not stated — widest adult range used; confirm sex to refine",
        }
    key = next(iter(ranges))
    return _with(key, f"{key.replace('_', ' ')} range (closest available)")


def _printed_direction(value: float, lab: dict) -> str | None:
    """Direction of the value against the range PRINTED on the lab's own report, if any."""
    lo, hi = lab.get("ref_low"), lab.get("ref_high")
    if lo is None and hi is None:
        return None
    if lo is not None and value < lo:
        return "low"
    if hi is not None and value > hi:
        return "high"
    return "normal"


def flag_lab_values(lab_values: list[dict], gender: str = None, age=None) -> list[dict]:
    """
    Layer 1: Rule-based flagging against ICMR reference ranges.

    Args:
        lab_values: list of { test, value, unit }
        gender: optional patient sex for range selection ("M", "Female", ...)
        age: optional age in years (or a raw string like "54 Years") for range selection

    Returns:
        list of flags: {
            test, value, unit,
            canonical, normal_range,
            severity, direction, message, source
        }
    """
    flags = []

    for lab in lab_values:
        test = lab.get("test", "")
        value = lab.get("value")
        unit = lab.get("unit", "")

        if value is None:
            continue

        try:
            numeric_val = float(value)
        except (TypeError, ValueError):
            continue

        canonical = _canonical_name(test)
        ref = _get_range(canonical, gender, age)
        printed_dir = _printed_direction(numeric_val, lab)
        lab_range = ({"min": lab.get("ref_low"), "max": lab.get("ref_high"), "unit": unit}
                     if printed_dir else None)

        if ref is None:
            # Unknown test: informational, unless the lab's own range says it is abnormal.
            severity = Severity.NORMAL
            message = f"{test}: {numeric_val} {unit} — no ICMR reference range available"
            source = "N/A"
            if printed_dir in ("low", "high"):
                lo, hi = lab.get("ref_low"), lab.get("ref_high")
                printed = f"{lo}–{hi}" if lo is not None and hi is not None else (
                    f"above {lo}" if lo is not None else f"up to {hi}")
                severity = Severity.MODERATE
                message = (f"{test}: {numeric_val} {unit} could not be graded against ICMR, but is "
                           f"outside the lab's printed range ({printed} {unit}): {printed_dir}.")
                source = "Lab's printed range"
            flags.append({
                "test": test,
                "value": numeric_val,
                "unit": unit,
                "canonical": canonical,
                "normal_range": None,
                "severity": severity,
                # Stays "unknown" so rules written for the ICMR-graded test cannot fire on it.
                "direction": "unknown",
                "message": message,
                "source": source,
                "flag_type": "population_range",
                "lab_range": lab_range,
                "lab_direction": printed_dir,
                "range_discordant": False,
                "unmapped": True,
            })
            continue

        ref_data = REFERENCE_RANGES.get(canonical, {})
        low = ref.get("min")
        high = ref.get("max")
        critical_low = ref_data.get("critical_low")
        critical_high = ref_data.get("critical_high")
        source = ref_data.get("source", "ICMR")

        basis = ref.get("basis")
        if normalise_name(test) in _SAMPLE_NOT_STATED:
            basis = f"{basis}; sample type not stated — graded as fasting"

        # Determine severity
        severity = Severity.NORMAL
        direction = "normal"
        message = f"{test}: {numeric_val} {unit} is within normal range ({low}–{high} {unit})"

        if critical_low is not None and numeric_val <= critical_low:
            severity = Severity.CRITICAL
            direction = "low"
            message = (
                f"{test}: {numeric_val} {unit} is CRITICALLY LOW "
                f"(critical threshold: {critical_low} {unit}, normal: {low}–{high} {unit}). "
                f"Immediate clinical attention required."
            )
        elif critical_high is not None and numeric_val >= critical_high:
            severity = Severity.CRITICAL
            direction = "high"
            message = (
                f"{test}: {numeric_val} {unit} is CRITICALLY HIGH "
                f"(critical threshold: {critical_high} {unit}, normal: {low}–{high} {unit}). "
                f"Immediate clinical attention required."
            )
        elif low is not None and numeric_val < low:
            diff_pct = ((low - numeric_val) / low) * 100
            severity = Severity.HIGH if diff_pct > 20 else Severity.MODERATE
            direction = "low"
            message = (
                f"{test}: {numeric_val} {unit} is below normal range "
                f"({low}–{high} {unit}) per {source}. "
                f"Deviation: {diff_pct:.1f}% below minimum."
            )
        elif high is not None and numeric_val > high:
            diff_pct = ((numeric_val - high) / high) * 100
            severity = Severity.HIGH if diff_pct > 20 else Severity.MODERATE
            direction = "high"
            message = (
                f"{test}: {numeric_val} {unit} is above normal range "
                f"({low}–{high} {unit}) per {source}. "
                f"Deviation: {diff_pct:.1f}% above maximum."
            )

        # The lab printed its own range (calibrated to its analyser). If it disagrees with
        # ICMR about whether this value is abnormal, say so — the clinician is holding that
        # report, and silently contradicting it is worse than showing both.
        discordant = printed_dir is not None and printed_dir != direction
        if discordant:
            message += (
                f" NOTE: the lab's own printed range ({lab.get('ref_low', '?')}–"
                f"{lab.get('ref_high', '?')} {unit}) reads this value as {printed_dir} — "
                f"ranges disagree; check units and the lab's method."
            )

        flags.append({
            "test": test,
            "value": numeric_val,
            "unit": unit,
            "canonical": canonical,
            "normal_range": {"min": low, "max": high, "unit": unit},
            "range_basis": basis,
            "lab_range": lab_range,
            "lab_direction": printed_dir,
            "range_discordant": discordant,
            "severity": severity,
            "direction": direction,
            "message": message,
            "source": source,
            "flag_type": "population_range",
        })

    return flags


def flag_trends(
    current_labs: list[dict],
    historical_labs: list[list[dict]],
    min_reports: int = 2,
) -> list[dict]:
    """
    Layer 2: Longitudinal trend flagging.
    Detects consistently worsening or declining values across visits.

    Args:
        current_labs:   lab values from the current report
        historical_labs: list of lab value lists from past reports (oldest first)
        min_reports:    minimum number of historical reports to compute trend

    Returns:
        list of trend flags: {
            test, trend_direction, values_over_time,
            severity, message
        }
    """
    trend_flags = []

    if len(historical_labs) < min_reports:
        return trend_flags

    # Build value series per test
    current_map = {_canonical_name(l["test"]): l for l in current_labs if l.get("value") is not None}

    # Collect historical values per test — skip nulls
    historical_map: dict[str, list[float]] = {}
    for report_labs in historical_labs:
        for lab in report_labs:
            if lab.get("value") is None:
                continue
            try:
                val = float(lab["value"])
            except (TypeError, ValueError):
                continue
            canon = _canonical_name(lab["test"])
            historical_map.setdefault(canon, []).append(val)

    for canon, hist_values in historical_map.items():
        if canon not in current_map:
            continue

        try:
            current_val = float(current_map[canon]["value"])
        except (TypeError, ValueError):
            continue

        unit = current_map[canon].get("unit", "")
        all_values = hist_values + [current_val]

        # Need at least 3 data points for trend
        if len(all_values) < 3:
            continue

        # Compute trend
        diffs = [all_values[i + 1] - all_values[i] for i in range(len(all_values) - 1)]
        consistently_decreasing = all(d < 0 for d in diffs)
        consistently_increasing = all(d > 0 for d in diffs)
        total_change_pct = (
            abs((current_val - all_values[0]) / all_values[0]) * 100
            if all_values[0] != 0 else 0
        )

        # Flag if change is meaningful (>10%)
        if total_change_pct < 10:
            continue

        ref = _get_range(canon)
        if ref is None:
            continue

        ref_min = ref.get("min", float("inf"))
        ref_max = ref.get("max", float("-inf"))

        direction = None
        if consistently_decreasing and current_val < ref_min:
            direction = "declining"
        elif consistently_increasing and current_val > ref_max:
            direction = "rising"
        elif consistently_decreasing and total_change_pct > 20:
            # Flag significant decline even if not yet below threshold
            direction = "declining"
        elif consistently_increasing and total_change_pct > 20:
            direction = "rising"

        if direction:
            severity = Severity.HIGH if total_change_pct > 25 else Severity.MODERATE
            trend_flags.append({
                "test": canon,
                "trend_direction": direction,
                "values_over_time": all_values,
                "total_change_pct": round(total_change_pct, 1),
                "unit": unit,
                "severity": severity,
                "message": (
                    f"{canon.replace('_', ' ').title()} shows a consistently {direction} trend "
                    f"across {len(all_values)} visits: {' → '.join(str(v) for v in all_values)} {unit}. "
                    f"Total change: {total_change_pct:.1f}%. "
                    f"Trend-based flagging may indicate worsening condition even when individual values appear borderline."
                ),
                "flag_type": "longitudinal_trend",
            })

    return trend_flags


# ── Layer 3: Personal-baseline deviation ──────────────────────────────────────

MIN_BASELINE_REPORTS = 3   # need this many PRIOR reports before trusting a mean/std
Z_MODERATE = 1.5
Z_HIGH = 2.5
MIN_PCT_CHANGE = 5.0       # ignore deviations smaller than this even if z-score is high
                           # (guards against flagging rounding-level noise on tests
                           # with very low natural per-patient variance, e.g. sodium)


def flag_baseline_deviation(
    current_labs: list[dict],
    historical_labs: list[list[dict]],
    min_reports: int = MIN_BASELINE_REPORTS,
) -> list[dict]:
    """
    Layer 3: Personal-baseline flagging.

    Unlike Layer 1 (population ICMR range) or Layer 2 (consistent directional
    trend), this flags a value that has drifted meaningfully from THIS
    patient's own historical mean — even if the value is still numerically
    inside the population-normal range and even if it isn't part of a smooth
    multi-visit trend. That's the point of it: it can catch a patient whose
    "normal for them" is a narrow band, before a swing crosses the (wider)
    population threshold that Layer 1 checks.

    A value is flagged only when BOTH:
      - |z-score| against the patient's own historical mean/stdev exceeds
        Z_MODERATE (needs >= min_reports prior values for the stdev to be
        statistically meaningful at all — with fewer, we skip rather than
        guess), AND
      - the percentage change from that mean exceeds MIN_PCT_CHANGE

    Severity is capped at HIGH — CRITICAL is reserved for genuine clinical
    thresholds (Layer 1), not a purely statistical personal-deviation score.

    Returns list of: {
        test, canonical, current_value, patient_mean, patient_stdev,
        z_score, pct_change_from_mean, unit, severity, message, flag_type
    }
    """
    baseline_flags = []

    current_map = {
        _canonical_name(l["test"]): l for l in current_labs if l.get("value") is not None
    }

    historical_map: dict[str, list[float]] = {}
    for report_labs in historical_labs:
        for lab in report_labs:
            if lab.get("value") is None:
                continue
            try:
                val = float(lab["value"])
            except (TypeError, ValueError):
                continue
            canon = _canonical_name(lab["test"])
            historical_map.setdefault(canon, []).append(val)

    for canon, hist_values in historical_map.items():
        if canon not in current_map or len(hist_values) < min_reports:
            continue

        try:
            current_val = float(current_map[canon]["value"])
        except (TypeError, ValueError):
            continue

        unit = current_map[canon].get("unit", "")
        mean = statistics.mean(hist_values)
        stdev = statistics.pstdev(hist_values)  # population stdev — this IS the full known history

        if stdev == 0 or mean == 0:
            continue  # no variance (or degenerate mean) to compare against

        z = (current_val - mean) / stdev
        pct_change = abs((current_val - mean) / mean) * 100

        if abs(z) < Z_MODERATE or pct_change < MIN_PCT_CHANGE:
            continue

        severity = Severity.HIGH if abs(z) >= Z_HIGH else Severity.MODERATE
        direction = "above" if z > 0 else "below"

        baseline_flags.append({
            "test": canon,
            "canonical": canon,
            "current_value": current_val,
            "patient_mean": round(mean, 2),
            "patient_stdev": round(stdev, 2),
            "z_score": round(z, 2),
            "pct_change_from_mean": round(pct_change, 1),
            "unit": unit,
            "direction": direction,
            "severity": severity,
            "message": (
                f"{canon.replace('_', ' ').title()}: {current_val} {unit} is {direction} "
                f"this patient's own historical average ({mean:.1f} {unit} across "
                f"{len(hist_values)} prior visits, ±{stdev:.1f}) by {pct_change:.1f}% "
                f"(z={z:.1f}) — unusual for THIS patient specifically, even if within "
                f"the general population range."
            ),
            "flag_type": "personal_baseline",
        })

    return baseline_flags


# ── Layer 4: Slope-based threshold forecasting ────────────────────────────────

MIN_FORECAST_POINTS = 3   # historical + current, need this many to trust a linear fit


def _avg_days_between(date_strs: list[str]) -> float | None:
    """Best-effort average days between consecutive dated visits, oldest-first.
    Returns None if fewer than 2 parseable dates."""
    parsed = []
    for d in date_strs:
        try:
            parsed.append(date.fromisoformat(d))
        except (TypeError, ValueError):
            continue
    if len(parsed) < 2:
        return None
    parsed.sort()
    span_days = (parsed[-1] - parsed[0]).days
    if span_days <= 0:
        return None
    return span_days / (len(parsed) - 1)


def _linear_fit(y: list[float]) -> tuple[float, float]:
    """Least-squares fit of y against x = 0..n-1. Returns (slope, intercept)."""
    n = len(y)
    x = list(range(n))
    x_mean = sum(x) / n
    y_mean = sum(y) / n
    num = sum((x[i] - x_mean) * (y[i] - y_mean) for i in range(n))
    den = sum((x[i] - x_mean) ** 2 for i in range(n))
    if den == 0:
        return 0.0, y_mean
    slope = num / den
    intercept = y_mean - slope * x_mean
    return slope, intercept


def flag_forecast(
    current_labs: list[dict],
    historical_labs: list[list[dict]],
    historical_dates: list[str] | None = None,
    min_points: int = MIN_FORECAST_POINTS,
) -> list[dict]:
    """
    Layer 4: Slope-based threshold-crossing projection.

    IMPORTANT — this is an illustrative estimate from a simple linear fit
    over a handful of points, NOT a validated clinical predictive model. It
    deliberately never drives the top-level risk_summary severity (see
    compute_risk_summary, which does not take forecast_flags) — a shaky
    extrapolation should never outrank an actual critical lab value. Severity
    here is always capped at MODERATE for that reason.

    Only fires when the value is moving monotonically toward the next
    clinically meaningful threshold ahead of it (population-normal boundary
    if still normal, else the critical boundary if already abnormal) — never
    when the series is flat or reversing direction.

    Returns list of: {
        test, canonical, current_value, slope_per_visit, unit,
        target_threshold, target_label, visits_to_cross,
        estimated_days_to_cross (nullable), severity, message, flag_type
    }
    """
    forecasts = []

    current_map = {
        _canonical_name(l["test"]): l for l in current_labs if l.get("value") is not None
    }

    historical_map: dict[str, list[float]] = {}
    for report_labs in historical_labs:
        for lab in report_labs:
            if lab.get("value") is None:
                continue
            try:
                val = float(lab["value"])
            except (TypeError, ValueError):
                continue
            canon = _canonical_name(lab["test"])
            historical_map.setdefault(canon, []).append(val)

    avg_days = _avg_days_between(historical_dates) if historical_dates else None

    for canon, hist_values in historical_map.items():
        if canon not in current_map:
            continue
        try:
            current_val = float(current_map[canon]["value"])
        except (TypeError, ValueError):
            continue

        series = hist_values + [current_val]
        if len(series) < min_points:
            continue

        # Require a strictly monotonic series — same bar flag_trends() uses —
        # so we never extrapolate from noisy, non-monotonic readings.
        diffs = [series[i + 1] - series[i] for i in range(len(series) - 1)]
        if not (all(d > 0 for d in diffs) or all(d < 0 for d in diffs)):
            continue

        slope, _ = _linear_fit(series)
        if slope == 0:
            continue

        unit = current_map[canon].get("unit", "")
        ref = _get_range(canon)
        ref_data = REFERENCE_RANGES.get(canon, {})
        if ref is None:
            continue
        low, high = ref.get("min"), ref.get("max")
        crit_low, crit_high = ref_data.get("critical_low"), ref_data.get("critical_high")

        target, label = None, None
        if slope < 0:  # declining
            if low is not None and current_val > low:
                target, label = low, "population-normal lower bound"
            elif crit_low is not None and current_val > crit_low:
                target, label = crit_low, "critical-low threshold"
        else:  # rising
            if high is not None and current_val < high:
                target, label = high, "population-normal upper bound"
            elif crit_high is not None and current_val < crit_high:
                target, label = crit_high, "critical-high threshold"

        if target is None:
            continue  # already past every threshold ahead of it, or test unknown

        visits_to_cross = (target - current_val) / slope
        if visits_to_cross <= 0:
            continue  # moving away from the target, not toward it
        visits_to_cross = math.ceil(visits_to_cross)

        estimated_days = round(avg_days * visits_to_cross) if avg_days else None
        eta = f"~{estimated_days} days" if estimated_days else f"~{visits_to_cross} visit(s)"

        forecasts.append({
            "test": canon,
            "canonical": canon,
            "current_value": current_val,
            "slope_per_visit": round(slope, 3),
            "unit": unit,
            "target_threshold": target,
            "target_label": label,
            "visits_to_cross": visits_to_cross,
            "estimated_days_to_cross": estimated_days,
            "severity": Severity.MODERATE,  # always capped — see docstring
            "message": (
                f"{canon.replace('_', ' ').title()} is moving "
                f"{'down' if slope < 0 else 'up'} by ~{abs(slope):.2f} {unit}/visit. "
                f"At this rate it would cross the {label} ({target} {unit}) in {eta}. "
                f"Illustrative linear projection only — not a validated predictive "
                f"model. Clinical correlation required."
            ),
            "flag_type": "forecast",
        })

    return forecasts


def compute_risk_summary(
    rule_flags: list[dict],
    trend_flags: list[dict],
    baseline_flags: list[dict] | None = None,
) -> dict:
    """
    Aggregate all flags into a top-level risk summary.
    `baseline_flags` (Layer 3, personal-deviation) is optional/backward-compatible.

    Severities are normalised first. They arrive here as "Severity.CRITICAL" strings (the tool
    layer stringifies them), and comparing those to the enum directly is always False: every
    lab flag then counted as nothing and a report with critical values was summarised as NORMAL.
    A severity that cannot be read at all is never treated as normal: it is counted in
    `unrecognized_severity_count` and holds the overall level at MODERATE or above.
    """
    baseline_flags = baseline_flags or []
    rule_sev = [normalize_severity(f.get("severity")) for f in rule_flags]
    all_severities = (
        rule_sev
        + [normalize_severity(f.get("severity")) for f in trend_flags]
        + [normalize_severity(f.get("severity")) for f in baseline_flags]
    )
    unrecognized = sum(1 for sev in all_severities if sev is None)

    if Severity.CRITICAL in all_severities:
        overall = Severity.CRITICAL
        color = "red"
    elif Severity.HIGH in all_severities:
        overall = Severity.HIGH
        color = "orange"
    elif Severity.MODERATE in all_severities or unrecognized:
        overall = Severity.MODERATE
        color = "yellow"
    else:
        overall = Severity.NORMAL
        color = "green"

    critical_flags = [f for f, sev in zip(rule_flags, rule_sev) if sev == Severity.CRITICAL]
    high_flags = [f for f, sev in zip(rule_flags, rule_sev) if sev == Severity.HIGH]

    return {
        "overall_severity": overall,
        "color": color,
        "total_flags": len(rule_flags) + len(trend_flags) + len(baseline_flags),
        "critical_count": len(critical_flags),
        "high_count": len(high_flags),
        "trend_count": len(trend_flags),
        "baseline_count": len(baseline_flags),
        "critical_tests": [f.get("test") for f in critical_flags],
        "unrecognized_severity_count": unrecognized,
        "requires_immediate_attention": overall == Severity.CRITICAL,
    }
