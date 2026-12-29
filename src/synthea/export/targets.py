"""Versioned reference targets and deterministic per-patient measurements (#55)."""

import hashlib
import copy
import json
import math
from datetime import datetime, timedelta
from pathlib import Path

import jsonschema
import numpy as np
import yaml

from synthea.export.terminology import system_uri
from synthea.helpers.resources import resource_path
from synthea.world.health_record import Code


class TargetError(ValueError):
    pass


def load_reference(path):
    """Validate before generation; retain a content hash, never an absolute path."""
    try:
        raw = Path(path).read_bytes()
        document = yaml.safe_load(raw)
        schema = json.loads(resource_path("targets/schema.json").read_text(encoding="utf-8"))
        jsonschema.Draft7Validator(schema, format_checker=jsonschema.FormatChecker()).validate(
            document
        )
    except (OSError, yaml.YAMLError, jsonschema.ValidationError) as error:
        raise TargetError(f"Invalid population targets: {error}") from error

    def finite(value):
        if isinstance(value, float) and not math.isfinite(value):
            raise TargetError("Target numbers must be finite")
        if isinstance(value, dict):
            for item in value.values():
                finite(item)
        elif isinstance(value, list):
            for item in value:
                finite(item)

    finite(document)
    seen = set()
    for target in document["targets"]:
        if target["id"] in seen:
            raise TargetError("Duplicate target id: " + target["id"])
        seen.add(target["id"])
        strata = target["stratification"]
        if strata.get("min_age", 0) > strata.get("max_age", 150):
            raise TargetError("Target min_age must not exceed max_age")
        metric = target["metric"]
        fields = set(target)
        if metric == "condition_prevalence":
            required, allowed = {"selector", "window_days"}, {"selector", "window_days"}
        elif metric == "medication_prevalence":
            required, allowed = {"window_days"}, {"selector", "window_days"}
        elif metric == "mortality_rate":
            required, allowed = {"window_days"}, {"window_days"}
            if target["window_days"] == 0:
                raise TargetError("Mortality needs a positive observation window")
        else:
            required = {"selector", "window_days", "observation_unit"}
            allowed = set(required)
            if metric == "observation_quantile":
                required.add("quantile")
                allowed.add("quantile")
            elif metric == "observation_fraction":
                # A share of numeric readings, or of coded answers.
                if "value_codes" in target:
                    required, allowed = {"selector", "window_days"}, {"selector", "window_days"}
                else:
                    required.add("threshold")
                    allowed.add("threshold")
        if "value_codes" in target and (
                metric != "observation_fraction"
                or target.get("measurement_basis", "recorded") == "simulated"):
            raise TargetError("value_codes requires a recorded observation_fraction")
        options = {"selector", "window_days", "observation_unit", "quantile", "threshold"}
        if target.get("measurement_basis", "recorded") == "simulated":
            if not metric.startswith("observation_") or not target.get("vital_sign"):
                raise TargetError("Simulated measurements require an observation metric and vital_sign")
        elif "vital_sign" in target:
            raise TargetError("vital_sign requires measurement_basis: simulated")
        if not required <= fields or (fields & options) - allowed:
            raise TargetError("Invalid measurement fields for " + metric)
        if target["window_days"] is None and metric != "condition_prevalence":
            raise TargetError("Only condition prevalence supports a lifetime window")
        threshold = target.get("threshold", {})
        if threshold.get("min", -math.inf) > threshold.get("max", math.inf):
            raise TargetError("Inverted observation threshold")
        if metric in ("condition_prevalence", "medication_prevalence", "observation_fraction"):
            if target["unit"] != "proportion" or not 0 <= target["value"] <= 1:
                raise TargetError("Prevalence targets require proportions between zero and one")
        elif metric == "mortality_rate":
            if target["unit"] != "1/year" or target["value"] < 0:
                raise TargetError("Mortality rates require nonnegative deaths per person-year")
        elif target["unit"] != target["observation_unit"]:
            raise TargetError("Observation statistic and measurement units must match")
    return document, hashlib.sha256(raw).hexdigest()


def birthday(birth, age):
    try:
        return birth.replace(year=birth.year + age)
    except ValueError:  # leap-day birthdays
        return birth.replace(year=birth.year + age, day=28)


def matches(codes, selector):
    return any(
        system_uri(c.system) == selector["system"] and str(c.code) in selector["codes"]
        for c in codes
    )


def measure(person, end, target):
    """Return one contribution, excluding ineligible people rather than zeros.

    Cross-sectional measures use living people at the reference date. Mortality
    counts deaths and exposure within the requested time and attained-age range.
    Missing numeric observations remain missing, never normal or zero.
    """
    end = datetime.fromisoformat(end) if isinstance(end, str) else end
    birth, death = person.birth_date, person.death_date
    if birth is None or birth > end:
        return None
    strata = target["stratification"]
    if "sex" in strata and person.attributes.get("gender") != strata["sex"]:
        return None
    region = person.attributes.get("region_code", person.attributes.get("state"))
    if "region" in strata and region != strata["region"]:
        return None
    metric = target["metric"]
    lower = birth if target["window_days"] is None else end - timedelta(days=target["window_days"])
    if metric == "mortality_rate":
        start = max(lower, birthday(birth, strata.get("min_age", 0)))
        upper = min(end, birthday(birth, strata.get("max_age", 149) + 1))
        stop = min(upper, death) if death else upper
        if stop <= start:
            return None
        event = bool(
            death
            and lower < death <= end
            and start < death <= upper
            and person.age_in_years(death) <= strata.get("max_age", 149)
        )
        return {"value": int(event), "exposure": (stop - start).total_seconds() / (365.25 * 86400)}
    if death and death <= end:
        return None
    age = person.age_in_years(end)
    if not strata.get("min_age", 0) <= age <= strata.get("max_age", 149):
        return None
    selector = target.get("selector")
    if metric in ("condition_prevalence", "medication_prevalence"):
        entries = (
            person.record.conditions
            if metric == "condition_prevalence"
            else person.record.medications
        )
        value = any(
            e.time <= end
            and (e.end_time is None or e.end_time > lower)
            and (selector is None or matches(e.codes, selector))
            and not getattr(e, "administration", False)
            for e in entries
        )
        return {"value": int(value)}
    if "value_codes" in target:
        answers = [
            (o.time, o.value) for o in person.record.observations
            if lower <= o.time <= end and matches(o.codes, selector) and isinstance(o.value, Code)
        ]
        if not answers:
            return {"value": None}
        answer = max(answers, key=lambda item: item[0])[1]
        return {"value": int(str(answer.code) in target["value_codes"])}
    latest = None
    if target.get("measurement_basis") == "simulated":
        reading = person.vital_signs.get(target["vital_sign"], {})
        value, time = reading.get("value"), reading.get("time")
        if (time is not None and lower <= time <= end
                and reading.get("unit") == target["observation_unit"]
                and isinstance(value, (int, float)) and not isinstance(value, bool)
                and math.isfinite(value)):
            latest = (time, float(value))
        if latest is None:
            return {"value": None}
        value = latest[1]
        if metric == "observation_fraction":
            threshold = target["threshold"]
            value = int(threshold.get("min", -math.inf) <= value <= threshold.get("max", math.inf))
        return {"value": value}
    for observation in person.record.observations:
        if not lower <= observation.time <= end:
            continue
        readings = [(observation.codes, observation.value, observation.unit)]
        readings.extend(([code], value, unit) for code, value, unit in observation.components)
        for codes, value, unit in readings:
            if (
                matches(codes, selector)
                and unit == target["observation_unit"]
                and isinstance(value, (int, float))
                and not isinstance(value, bool)
                and math.isfinite(value)
            ):
                if latest is None or observation.time >= latest[0]:
                    latest = (observation.time, float(value))
    if latest is None:
        return {"value": None}
    value = latest[1]
    if metric == "observation_fraction":
        threshold = target["threshold"]
        value = int(threshold.get("min", -math.inf) <= value <= threshold.get("max", math.inf))
    return {"value": value}


class ReferenceTargets:
    def __init__(self, path, role):
        self.document, self.sha256 = load_reference(path)
        self.role = role
        self._reset()

    def _reset(self):
        self.accumulators = {
            t["id"]: {"eligible": 0, "n": 0, "sum": 0.0, "exposure": 0.0, "values": []}
            for t in self.document["targets"]
        }

    def simulated_view(self):
        """Separate BMI physiology diagnostics; never fill missing clinical records."""
        targets = []
        for target in self.document["targets"]:
            if (target["metric"].startswith("observation_")
                    and target.get("measurement_basis", "recorded") == "recorded"
                    and target.get("selector") == {"system": "http://loinc.org", "codes": ["39156-5"]}
                    and target.get("observation_unit") == "kg/m2"):
                t = copy.deepcopy(target)
                t.update(id=t["id"] + "-simulated", measurement_basis="simulated",
                         vital_sign="Body Mass Index", window_days=7,
                         label=t["label"] + " (simulated current BMI)",
                         definition="Current simulated BMI, updated within seven days; not a recorded clinical observation.")
                targets.append(t)
        if not targets:
            return None
        result = copy.copy(self)
        result.document = dict(self.document, targets=targets)
        result.role = "derived-simulated:" + self.role
        result._reset()
        return result

    def sample(self, person, end):
        return {t["id"]: measure(person, end, t) for t in self.document["targets"]}

    def add(self, samples):
        for target in self.document["targets"]:
            value = samples[target["id"]]
            if value is None:
                continue
            acc = self.accumulators[target["id"]]
            acc["eligible"] += 1
            if value["value"] is None:
                continue
            acc["n"] += 1
            acc["sum"] += value["value"]
            acc["exposure"] += value.get("exposure", 0.0)
            if target["metric"] == "observation_quantile":
                acc["values"].append(value["value"])

    def result(self):
        checks = []
        for target in self.document["targets"]:
            acc = self.accumulators[target["id"]]
            observed = None
            if acc["n"]:
                if target["metric"] == "mortality_rate":
                    observed = acc["sum"] / acc["exposure"]
                elif target["metric"] == "observation_quantile":
                    observed = float(np.quantile(acc["values"], target["quantile"]))
                else:
                    observed = acc["sum"] / acc["n"]
            coverage = acc["n"] / acc["eligible"] if acc["eligible"] else 0.0
            tolerance = target["tolerance"]
            margin = tolerance["value"] * (
                abs(target["value"]) if tolerance["type"] == "relative" else 1
            )
            sufficient = acc["n"] >= target.get("min_samples", 30) and coverage >= target.get(
                "min_coverage", 0.8
            )
            passed = (
                sufficient
                and observed is not None
                and abs(observed - target["value"]) <= margin + 1e-12
            )
            checks.append(
                dict(
                    target,
                    observed=observed,
                    expected=target["value"],
                    lower=target["value"] - margin,
                    upper=target["value"] + margin,
                    eligible=acc["eligible"],
                    samples=acc["n"],
                    coverage=coverage,
                    person_years=acc["exposure"] if target["metric"] == "mortality_rate" else None,
                    passed=passed,
                    status=("pass" if passed else "fail") if sufficient else "insufficient_data",
                    measurement_basis=target.get("measurement_basis", "recorded"),
                    missing=acc["eligible"] - acc["n"],
                    insufficient_reasons=(
                        (["sample_size"] if acc["n"] < target.get("min_samples", 30) else [])
                        + (["measurement_coverage"] if coverage < target.get("min_coverage", 0.8) else [])
                    ),
                    events=acc["sum"] if target["metric"] == "mortality_rate" else None,
                )
            )
        return checks

    def provenance(self):
        return {
            "role": self.role,
            "schema": self.document["schema"],
            "locale": self.document["locale"],
            "version": self.document["version"],
            "sha256": self.sha256,
        }
