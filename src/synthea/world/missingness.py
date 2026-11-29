"""Declared observation-missingness mechanisms, applied after simulation."""

import hashlib
import json
import math
from collections import Counter
from pathlib import Path

import jsonschema
import yaml

from synthea.export.terminology import system_uri
from synthea.helpers.resources import resource_path

PREFIX = "generate.missingness."
SCHEMA = "tietai.missingness-truth/v1"


def codes(entries):
    return [
        {"system": system_uri(c.system), "code": str(c.code), "display": c.display} for c in entries
    ]


def load_rules(config, locale):
    paths = []
    if locale.missingness_rules_file:
        path = locale.data_path(locale.missingness_rules_file)
        if path is None:
            raise ValueError("Missing locale missingness rules file")
        paths.append((path, "locale:" + locale.code))
    extra = config.get(PREFIX + "rules")
    if extra:
        paths.append((Path(extra), "configured"))
    schema = json.loads(resource_path("missingness/rules.schema.json").read_text(encoding="utf-8"))
    rules, sources, seen = [], [], set()
    for path, role in paths:
        raw = Path(path).read_bytes()
        try:
            document = yaml.safe_load(raw)
            jsonschema.Draft7Validator(schema).validate(document)
        except (yaml.YAMLError, jsonschema.ValidationError) as error:
            raise ValueError(f"Invalid missingness rules: {path}: {error}") from error
        for rule in document["rules"]:
            if rule["id"] in seen:
                raise ValueError("Duplicate missingness rule: " + rule["id"])
            seen.add(rule["id"])
            when = rule.get("when", {})
            if rule["mechanism"] == "MCAR" and when:
                raise ValueError("MCAR rules cannot depend on patient context or values")
            if rule["mechanism"] == "MAR" and (not when or "value" in when):
                raise ValueError(
                    "MAR requires observed context and cannot depend on the removed value"
                )
            if rule["mechanism"] == "MNAR" and "value" not in when:
                raise ValueError("MNAR requires dependence on the removed value")
            for bounds in (when, when.get("value", {})):
                for key in ("min_age", "max_age", "min", "max"):
                    if key in bounds and not math.isfinite(bounds[key]):
                        raise ValueError("Missingness bounds must be finite")
                for low, high in (("min", "max"), ("min_age", "max_age")):
                    if bounds.get(low, -math.inf) > bounds.get(high, math.inf):
                        raise ValueError("Inverted missingness bounds")
            if not math.isfinite(rule["probability"]):
                raise ValueError("Missingness probabilities must be finite")
            rules.append(rule)
        sources.append(
            {
                "role": role,
                "version": document["version"],
                "sha256": hashlib.sha256(raw).hexdigest(),
            }
        )
    if not rules:
        raise ValueError("Missingness is enabled but no rules are configured")
    return rules, sources


def matches_codes(actual, selector):
    return any(
        system_uri(c.system) == selector["system"] and str(c.code) in selector["codes"]
        for c in actual
    )


def context(person, observation):
    encounter = observation.encounter
    provider = getattr(encounter, "provider", None)
    birth = person.attributes.get("birth_date")
    time = observation.time
    age = (
        None
        if birth is None
        else time.year - birth.year - ((time.month, time.day) < (birth.month, birth.day))
    )
    conditions = [
        condition
        for condition in person.record.conditions
        if condition.time <= time and (condition.end_time is None or condition.end_time > time)
    ]
    return {
        "age": age,
        "encounter_class": encounter.encounter_class.value if encounter else None,
        "site_id": provider.id if provider else None,
        # A declared profile can refine the existing organization type. It is
        # scenario metadata, not a model of site behavior or clinical quality.
        "site_profile": (
            getattr(provider, "missingness_profile", None)
            or getattr(provider, "organization_type", None)
        ),
        "active_conditions": codes([code for c in conditions for code in c.codes]),
    }


def eligible(rule, observation, observed):
    select = rule.get("select", {})
    if "categories" in select and observation.category not in select["categories"]:
        return False
    if "codes" in select and not matches_codes(observation.codes, select["codes"]):
        return False
    when = rule.get("when", {})
    for selector, key in (
        ("encounter_classes", "encounter_class"),
        ("site_profiles", "site_profile"),
    ):
        if selector in when and observed[key] not in when[selector]:
            return False
    if "min_age" in when or "max_age" in when:
        age = observed["age"]
        if age is None or not when.get("min_age", -math.inf) <= age <= when.get(
            "max_age", math.inf
        ):
            return False
    if "condition" in when:
        condition = when["condition"]
        if not any(
            c["system"] == condition["system"] and c["code"] in condition["codes"]
            for c in observed["active_conditions"]
        ):
            return False
    if "value" in when:
        bounds = when["value"]
        value = observation.value
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or observation.unit != bounds["unit"]
        ):
            return False
        if not bounds.get("min", -math.inf) <= value <= bounds.get("max", math.inf):
            return False
    return True


def original_observation(observation):
    """Keep scalar and panel values in truth with their original identifiers."""
    value = observation.value
    if hasattr(value, "code") and hasattr(value, "system"):
        value = {"coding": codes([value])}
    return {
        "id": observation.id,
        "time": observation.time.isoformat(),
        "codes": codes(observation.codes),
        "category": observation.category,
        "value": value,
        "unit": observation.unit,
        "components": [
            {"code": codes([code])[0], "value": value, "unit": unit}
            for code, value, unit in observation.components
        ],
        "reference_range": observation.reference_range,
        "interpretation": observation.interpretation,
    }


class MissingnessModel:
    def __init__(self, config, locale):
        self.rules, self.sources = load_rules(config, locale)
        self.seed = int(config.get(PREFIX + "seed", 0))

    def apply(self, person):
        """Remove observed measurements without changing the simulation RNG/state.

        First matching rule owns the trial, even when its draw retains the
        observation. Panels are removed as a whole, never partially by accident.
        """
        if hasattr(person, "missingness_truth"):
            raise ValueError("Missingness has already been applied to this patient")
        record = person.record
        truth, removed, counts = [], set(), {r["id"]: Counter() for r in self.rules}
        for observation in record.observations:
            if observation.value is None and not any(
                value is not None for _, value, _ in observation.components
            ):
                # An already absent result is not a newly removed measurement.
                continue
            observed = context(person, observation)
            for rule in self.rules:
                if not eligible(rule, observation, observed):
                    continue
                counts[rule["id"]]["eligible"] += 1
                payload = json.dumps([self.seed, person.seed, observation.id, rule["id"]]).encode()
                draw = int.from_bytes(hashlib.sha256(payload).digest()[:8], "big") / 2**64
                if draw < rule["probability"]:
                    removed.add(observation.id)
                    counts[rule["id"]]["removed"] += 1
                    truth.append(
                        {
                            "schema": SCHEMA,
                            "patient_id": person.uuid,
                            "simulation_patient_id": person.id,
                            "encounter_id": (
                                observation.encounter.id if observation.encounter else None
                            ),
                            "observation_id": observation.id,
                            "mechanism": rule["mechanism"] + ":" + rule["id"],
                            "rule_id": rule["id"],
                            "probability": rule["probability"],
                            "context": observed,
                            "observation": original_observation(observation),
                        }
                    )
                break
        record.observations[:] = [o for o in record.observations if o.id not in removed]
        for owner in list(record.encounters) + list(record.reports):
            owner.observations[:] = [o for o in owner.observations if o.id not in removed]
        for key, entries in list(record._by_state.items()):
            entries[:] = [e for e in entries if e.id not in removed]
            if not entries:
                del record._by_state[key]
        record._latest_observation.clear()
        for observation in record.observations:
            for code in observation.codes:
                record._latest_observation[str(code.code)] = observation
        person.missingness_truth = sorted(truth, key=lambda row: row["observation_id"])
        person.missingness_summary = {
            "original_observations": len(record.observations) + len(removed),
            "removed_observations": len(removed),
            "rules": {
                key: {"eligible": value["eligible"], "removed": value["removed"]}
                for key, value in counts.items()
            },
        }
