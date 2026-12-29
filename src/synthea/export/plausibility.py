"""Offline, evidence-labelled plausibility checks for exported patient datasets."""

import calendar
import hashlib
import json
import math
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

import jsonschema
import yaml

from synthea.export.targets import birthday, load_reference
from synthea.helpers.resources import resource_path
from synthea.world.prescribing import availability

#: A population share is only reported when chance explains it this rarely.
PREVALENCE_ALPHA = 0.01
#: Below this many people a share says nothing.
PREVALENCE_MIN_SAMPLES = 30


class PlausibilityError(ValueError):
    pass


def load_rules(locale, extra=()):
    paths = [resource_path("validation/plausibility.yml")]
    if locale.validation_rules_file:
        path = locale.data_path(locale.validation_rules_file)
        if path is None:
            raise PlausibilityError("Locale validation rules file is missing")
        paths.append(path)
    paths.extend(Path(path) for path in extra)
    schema = json.loads(resource_path("validation/rules.schema.json").read_text(encoding="utf-8"))
    rules, sources, seen = [], [], {"input-integrity", "dirty-data-label"}
    for path in paths:
        try:
            raw = path.read_bytes()
            document = yaml.safe_load(raw)
            jsonschema.Draft7Validator(schema).validate(document)
            for rule in document["rules"]:
                common = {"id", "kind", "severity", "source", "rationale"}
                selectors = {"system", "codes"}
                allowed = {
                    "references": common,
                    "temporal": common,
                    "medication_reason": common,
                    "sex_code": common | selectors | {"resource_types", "expected_gender"},
                    "age_code": common | selectors | {"resource_types", "min_age", "max_age"},
                    "quantity": common | selectors | {"units", "min", "max"},
                    "medication_life": common,
                    "active_medication": common | selectors | {"max_active"},
                    "withdrawn_medication": common | selectors | {"withdrawn"},
                    "medication_availability": common,
                    "contraindicated_medication": common
                    | selectors
                    | {"other_codes", "with_medications"},
                    "population_prevalence": common | {"targets"},
                    "requires_condition": common | selectors | {"other_codes"},
                    "excludes_condition": common | selectors | {"other_codes"},
                }
                if set(rule) - allowed[rule["kind"]]:
                    raise PlausibilityError("Fields do not apply to rule kind: " + rule["id"])
                if rule["id"] in seen:
                    raise PlausibilityError("Duplicate rule ID: " + rule["id"])
                for key in ("min", "max", "min_age", "max_age"):
                    if key in rule and not math.isfinite(rule[key]):
                        raise PlausibilityError("Rule bounds must be finite: " + rule["id"])
                for low, high in (("min", "max"), ("min_age", "max_age")):
                    if rule.get(low, -math.inf) > rule.get(high, math.inf):
                        raise PlausibilityError("Inverted rule bounds: " + rule["id"])
                seen.add(rule["id"])
                rules.append(rule)
            sources.append(
                {
                    "name": path.name,
                    "version": document["version"],
                    "sha256": hashlib.sha256(raw).hexdigest(),
                }
            )
        except (OSError, yaml.YAMLError, jsonschema.ValidationError) as error:
            raise PlausibilityError(f"Invalid rules file {path}: {error}") from error
    return rules, sources


def load_prevalence_targets(locale, rules):
    """The pack's reference targets that a prevalence rule names, by id."""
    named = {i for rule in rules if rule["kind"] == "population_prevalence" for i in rule["targets"]}
    if not named:
        return {}
    path = locale.data_path(locale.targets_file) if locale.targets_file else None
    if path is None:
        raise PlausibilityError("Prevalence rules need the locale's population targets")
    targets = {t["id"]: t for t in load_reference(path)[0]["targets"] if t["id"] in named}
    unusable = [t["id"] for t in targets.values()
                if t["metric"] != "condition_prevalence" and "value_codes" not in t]
    if unusable or named - set(targets):
        raise PlausibilityError(
            "Prevalence rules name unusable targets: " + ", ".join(sorted(unusable or named - set(targets))))
    return targets


def binomial_tail(k, n, p, upper):
    """``P(X >= k)`` or ``P(X <= k)`` for a binomial count."""
    if p <= 0 or p >= 1:
        return 1.0 if (k <= n * p if upper else k >= n * p) else 0.0
    span = range(k, n + 1) if upper else range(0, k + 1)
    return min(1.0, sum(
        math.exp(math.lgamma(n + 1) - math.lgamma(i + 1) - math.lgamma(n - i + 1)
                 + i * math.log(p) + (n - i) * math.log1p(-p))
        for i in span))


def time_interval(value):
    """Preserve FHIR date precision, comparing only definite chronology errors."""
    if not isinstance(value, str):
        raise ValueError("date must be a string")
    if re.fullmatch(r"\d{4}(?:-\d{2}(?:-\d{2})?)?", value):
        parts = [int(p) for p in value.split("-")]
        year, month, day = (parts + [1, 1])[:3]
        start = datetime(year, month, day, tzinfo=timezone.utc)
        if len(parts) == 1:
            end = datetime(year, 12, 31, 23, 59, 59, 999999, tzinfo=timezone.utc)
        elif len(parts) == 2:
            end = datetime(
                year,
                month,
                calendar.monthrange(year, month)[1],
                23,
                59,
                59,
                999999,
                tzinfo=timezone.utc,
            )
        else:
            end = start.replace(hour=23, minute=59, second=59, microsecond=999999)
        return start, end
    if not re.fullmatch(
        r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})", value
    ):
        raise ValueError("expected a FHIR date or timezone-qualified dateTime")
    moment = datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)
    return moment, moment


def _references(node, path=""):
    if isinstance(node, dict):
        if "reference" in node:
            yield path, node
        for key, value in node.items():
            yield from _references(value, path + "/" + key)
    elif isinstance(node, list):
        for index, value in enumerate(node):
            yield from _references(value, path + "/" + str(index))


def _coded(resource, rule):
    return any(
        c.get("system") == rule["system"] and c.get("code") in rule["codes"]
        for c in resource.get("code", {}).get("coding", [])
    )


def _medication_coded(resource, rule):
    return _coded({"code": resource.get("medicationCodeableConcept", {})}, rule)


def _age(event, birth):
    return event.year - birth.year - ((event.month, event.day) < (birth.month, birth.day))


class Validator:
    def __init__(self, rules, max_findings=1000, targets=None):
        self.rules, self.max_findings = rules, max_findings
        self.targets = targets or {}
        self.population = {}
        self.findings, self.counts, self.resources, self.patients = (
            {"error": [], "warning": []},
            Counter(),
            Counter(),
            set(),
        )
        self.checked = Counter()
        self.skipped = Counter()
        self.rule_findings = Counter()
        self.coverage = {kind: Counter() for kind in ("sex_code", "age_code", "quantity")}
        self.uncovered = {kind: Counter() for kind in self.coverage}
        self.dirty = False

    def issue(self, rule, file, resource, message, path="", severity=None):
        severity = severity or rule["severity"]
        self.counts[severity] += 1
        self.rule_findings[rule["id"]] += 1
        if len(self.findings[severity]) < self.max_findings:
            self.findings[severity].append(
                {
                    "rule": rule["id"],
                    "severity": severity,
                    "file": file,
                    "resource": resource.get("resourceType", "?")
                    + "/"
                    + str(resource.get("id", "?")),
                    "path": path,
                    "message": message,
                }
            )

    def input_error(self, file, message):
        self.issue({"id": "input-integrity", "severity": "error"}, file, {}, message)

    def context(self, entries, file):
        index, resources = {}, []
        for entry in entries:
            resource = entry.get("resource") if isinstance(entry, dict) else None
            if (
                not isinstance(resource, dict)
                or not isinstance(resource.get("resourceType"), str)
                or not resource["resourceType"]
                or not isinstance(resource.get("id"), str)
                or not resource["id"]
            ):
                self.input_error(
                    file, "Each entry requires a resourceType and nonempty resource id"
                )
                continue
            key = resource["resourceType"] + "/" + resource["id"]
            aliases = [key]
            if isinstance(entry.get("fullUrl"), str):
                aliases.append(entry["fullUrl"])
            for alias in aliases:
                if alias in index and index[alias] != resource:
                    self.input_error(file, "Conflicting resource identity: " + alias)
                index[alias] = resource
            resources.append(resource)
        return resources, index

    @staticmethod
    def resolve(reference, index, container):
        if not isinstance(reference, str):
            return None
        if reference == "#":
            return container
        if reference.startswith("#"):
            return next(
                (r for r in container.get("contained", []) if r.get("id") == reference[1:]), None
            )
        return index.get(reference)

    def check(self, resources, index, file):
        for resource in resources:
            kind = resource["resourceType"]
            self.resources[kind] += 1
            self.record_coverage(resource)
            if kind == "Patient":
                self.patients.add(resource["id"])
            if any(
                tag.get("system") == "urn:tietai:synthea:data-quality"
                and tag.get("code") == "intentionally-dirty"
                for tag in resource.get("meta", {}).get("tag", [])
            ):
                self.dirty = True
            reference = resource.get("subject", resource.get("patient", {})).get("reference")
            patient = resource if kind == "Patient" else self.resolve(reference, index, resource)
            if patient and patient.get("resourceType") != "Patient":
                patient = None
            for rule in self.rules:
                category = rule["kind"]
                if category == "references":
                    self.references(resource, index, file, rule)
                elif category == "temporal" and kind in ("Patient", "Encounter"):
                    self.temporal(resource, patient, file, rule)
                elif category == "medication_reason" and kind == "MedicationRequest":
                    self.checked[rule["id"]] += 1
                    codes = resource.get("reasonCode", [])
                    reasons = resource.get("reasonReference", [])
                    documented = any(
                        c.get("text") or any(v.get("code") for v in c.get("coding", []))
                        for c in codes
                    )
                    documented |= any(
                        r.get("reference") or r.get("identifier", {}).get("value") for r in reasons
                    )
                    if not documented:
                        self.issue(
                            rule,
                            file,
                            resource,
                            "No documented medication indication; clinical appropriateness is undetermined",
                            "/reasonCode",
                        )
                elif (
                    category in ("sex_code", "age_code")
                    and kind in rule["resource_types"]
                    and _coded(resource, rule)
                ):
                    self.patient_rule(resource, patient, file, rule)
                elif category == "quantity" and kind == "Observation":
                    self.quantity(resource, file, rule)
        self.patient_records(resources, index, file)

    def patient_records(self, resources, index, file):
        """Rules that compare entries of one patient with each other."""
        records = {}
        for resource in resources:
            kind = resource["resourceType"]
            if kind not in ("MedicationRequest", "Condition", "Encounter", "Observation"):
                continue
            patient = self.resolve(resource.get("subject", {}).get("reference"), index, resource)
            if patient is None or patient.get("resourceType") != "Patient":
                continue
            record = records.setdefault(patient["id"], {"Patient": patient})
            record.setdefault(kind, []).append(resource)
        for record in records.values():
            if self.targets:
                self.collect(record)
            for rule in self.rules:
                if rule["kind"] == "medication_availability":
                    self.availability_rule(record, file, rule)
                elif rule["kind"] == "contraindicated_medication":
                    self.contraindication_rule(record, file, rule)
                elif rule["kind"] in ("medication_life", "active_medication", "withdrawn_medication"):
                    self.medication_rule(record, file, rule)
                elif rule["kind"] in ("requires_condition", "excludes_condition"):
                    self.condition_rule(record, file, rule)

    def medication_rule(self, record, file, rule):
        requests = record.get("MedicationRequest", [])
        if "codes" in rule:
            requests = [r for r in requests if _medication_coded(r, rule)]
        self.checked[rule["id"]] += len(requests)
        active = [r for r in requests if r.get("status") == "active"]
        if rule["kind"] == "active_medication":
            products = {
                c["code"]: r
                for r in active
                for c in r["medicationCodeableConcept"]["coding"]
                if c.get("code") in rule["codes"]
            }
            if len(products) > rule["max_active"]:
                self.issue(
                    rule,
                    file,
                    next(iter(products.values())),
                    f"{len(products)} active at once: " + ", ".join(sorted(products)),
                    "/status",
                )
            return
        if rule["kind"] == "medication_life":
            patient = record["Patient"]
            limit = self.parsed_time(
                patient.get("deceasedDateTime"), rule, file, patient, "/deceasedDateTime"
            )
            if limit is None:
                return
            ordered, taken, current = "Ordered after death", "Active after death", True
        else:
            limit = time_interval(rule["withdrawn"])
            ordered, taken = "Ordered after withdrawal", "Active after withdrawal"
            # An open course is only contradictory once the record itself
            # runs past the date: a run may end before the withdrawal.
            starts = [
                self.parsed_time(
                    e.get("period", {}).get("start"), rule, file, e, "/period/start"
                )
                for e in record.get("Encounter", [])
            ]
            current = any(s and s[0] > limit[1] for s in starts)
        for request in requests:
            moment = self.parsed_time(
                request.get("authoredOn"), rule, file, request, "/authoredOn"
            )
            if moment and moment[0] > limit[1]:
                self.issue(rule, file, request, ordered, "/authoredOn")
            elif current and request.get("status") == "active":
                self.issue(rule, file, request, taken, "/status")

    def availability_rule(self, record, file, rule):
        first = availability()
        for request in record.get("MedicationRequest", []):
            days = [
                first[c["code"]].date().isoformat()
                for c in request.get("medicationCodeableConcept", {}).get("coding", [])
                if c.get("code") in first
            ]
            if not days:
                continue
            self.checked[rule["id"]] += 1
            ordered = request.get("authoredOn")
            moment = self.parsed_time(ordered, rule, file, request, "/authoredOn")
            if moment and moment[1] < time_interval(max(days))[0]:
                self.issue(rule, file, request, "Ordered before " + max(days), "/authoredOn")

    def contraindication_rule(self, record, file, rule):
        requests = record.get("MedicationRequest", [])
        # What forbids the medicine: a condition over its duration, or another
        # medicine for as long as its request stays active.
        periods = [
            (c.get("onsetDateTime"), c.get("abatementDateTime"), "abatementDateTime" not in c)
            for c in record.get("Condition", [])
            if any(x.get("code") in rule["other_codes"] for x in c.get("code", {}).get("coding", []))
        ]
        periods += [
            (r.get("authoredOn"), None if r.get("status") == "active" else r.get("authoredOn"),
             r.get("status") == "active")
            for r in requests
            if _medication_coded(r, dict(rule, codes=rule["with_medications"]))
        ]
        for request in requests:
            if not _medication_coded(request, rule):
                continue
            self.checked[rule["id"]] += 1
            ordered = self.parsed_time(request.get("authoredOn"), rule, file, request, "/authoredOn")
            if ordered is None:
                continue
            for start, end, current in periods:
                started = time_interval(start) if start else None
                ended = time_interval(end) if end else None
                during = started and started[1] <= ordered[0] and (
                    ended is None or ordered[1] < ended[0])
                if during or (current and request.get("status") == "active"):
                    self.issue(rule, file, request, "Taken while contraindicated", "/authoredOn")
                    break

    def collect(self, record):
        """Keep what the prevalence rules need until every patient is read."""
        patient = record["Patient"]
        birth = datetime.fromisoformat(patient["birthDate"][:10])
        starts = [e.get("period", {}).get("start") for e in record.get("Encounter", [])]
        self.population[patient["id"]] = {
            "birth": birth.replace(tzinfo=timezone.utc),
            "dead": "deceasedDateTime" in patient,
            "last": max((time_interval(s)[0] for s in starts if s), default=None),
            "conditions": [
                (c.get("abatementDateTime"), [x.get("code") for x in c.get("code", {}).get("coding", [])])
                for c in record.get("Condition", [])
            ],
            "answers": [
                (o["effectiveDateTime"], [x.get("code") for x in o.get("code", {}).get("coding", [])],
                 [x.get("code") for x in o["valueCodeableConcept"].get("coding", [])])
                for o in record.get("Observation", [])
                if "valueCodeableConcept" in o and "effectiveDateTime" in o
            ],
        }

    def prevalence(self):
        """Compare shares of the living population with the locale's targets."""
        # The reference date is not in the records: use the latest visit.
        ends = [p["last"] for p in self.population.values() if p["last"]]
        if not ends:
            return
        end = max(ends)
        for rule in self.rules:
            if rule["kind"] != "population_prevalence":
                continue
            for name in rule["targets"]:
                target = self.targets[name]
                strata, codes = target["stratification"], set(target["selector"]["codes"])
                window = target["window_days"]
                since = None if window is None else end - timedelta(days=window)
                hits = []
                for person in self.population.values():
                    age = _age(end, person["birth"])
                    if person["dead"] or not (
                            strata.get("min_age", 0) <= age <= strata.get("max_age", 149)):
                        continue
                    if "value_codes" in target:
                        given = [a for a in person["answers"]
                                 if codes & set(a[1]) and time_interval(a[0])[0] >= since]
                        if given:
                            latest = max(given, key=lambda a: time_interval(a[0])[0])
                            hits.append(bool(set(target["value_codes"]) & set(latest[2])))
                    else:
                        hits.append(any(
                            codes & set(found)
                            and (since is None or ended is None or time_interval(ended)[0] > since)
                            for ended, found in person["conditions"]))
                count, total = sum(hits), len(hits)
                if total < PREVALENCE_MIN_SAMPLES:
                    self.skipped[rule["id"]] += 1
                    continue
                self.checked[rule["id"]] += 1
                tolerance = target["tolerance"]
                margin = tolerance["value"] * (
                    target["value"] if tolerance["type"] == "relative" else 1)
                low, high = target["value"] - margin, target["value"] + margin
                share = count / total
                if (share > high and binomial_tail(count, total, high, True) < PREVALENCE_ALPHA) or (
                        share < low and binomial_tail(count, total, low, False) < PREVALENCE_ALPHA):
                    self.issue(
                        rule, "", {},
                        f"{name}: {count} of {total} people ({share:.1%}); expected "
                        f"{max(0, low):.2%} to {high:.2%}",
                    )

    def condition_rule(self, record, file, rule):
        conditions = record.get("Condition", [])
        matching = [c for c in conditions if _coded(c, rule)]
        self.checked[rule["id"]] += len(matching)
        other = any(_coded(c, dict(rule, codes=rule["other_codes"])) for c in conditions)
        if matching and other != (rule["kind"] == "requires_condition"):
            self.issue(
                rule,
                file,
                matching[0],
                (
                    "Finding excludes another one in the same record"
                    if other
                    else "Complication recorded without its underlying diagnosis"
                ),
                "/code",
            )

    def record_coverage(self, resource):
        kind = resource["resourceType"]
        categories = (
            ("quantity",)
            if kind == "Observation"
            else (("sex_code", "age_code") if kind in ("Condition", "Procedure") else ())
        )
        nodes = [resource]
        if kind == "Observation":
            nodes += resource.get("component", [])
        for category in categories:
            candidates = [
                r
                for r in self.rules
                if r["kind"] == category and (category == "quantity" or kind in r["resource_types"])
            ]
            for node in nodes:
                codings = node.get("code", {}).get("coding", [])
                self.coverage[category]["occurrences"] += 1
                if any(_coded(node, rule) for rule in candidates):
                    self.coverage[category]["matched_occurrences"] += 1
                else:
                    self.coverage[category]["unmatched_occurrences"] += 1
                    for coding in codings:
                        self.uncovered[category][
                            (str(coding.get("system", "")), str(coding.get("code", "")))
                        ] += 1

    def references(self, resource, index, file, rule):
        for path, node in _references(resource):
            self.checked[rule["id"]] += 1
            ref = node["reference"]
            target = self.resolve(ref, index, resource)
            if target is None:
                external = isinstance(ref, str) and ref.startswith(("http://", "https://"))
                self.issue(
                    rule,
                    file,
                    resource,
                    (
                        "External reference not verified offline"
                        if external
                        else "Unresolved local reference: " + str(ref)
                    ),
                    path,
                    severity="warning" if external else None,
                )
                continue
            if node.get("type") and node["type"].rsplit("/", 1)[-1] != target["resourceType"]:
                self.issue(
                    rule, file, resource, "Reference type differs from resolved resource", path
                )
            if resource["resourceType"] == "MedicationRequest" and path.startswith(
                "/reasonReference/"
            ):
                if target["resourceType"] not in ("Condition", "Observation"):
                    self.issue(
                        rule,
                        file,
                        resource,
                        "Medication reason must reference a Condition or Observation",
                        path,
                    )
                subject = self.resolve(
                    resource.get("subject", {}).get("reference"), index, resource
                )
                reason_subject = self.resolve(
                    target.get("subject", {}).get("reference"), index, target
                )
                if subject and reason_subject and subject.get("id") != reason_subject.get("id"):
                    self.issue(
                        rule, file, resource, "Medication reason belongs to another patient", path
                    )

    def parsed_time(self, value, rule, file, resource, path):
        if value is None:
            return None
        try:
            return time_interval(value)
        except (ValueError, TypeError, OverflowError):
            self.issue(rule, file, resource, "Invalid date or dateTime", path)
            return None

    def temporal(self, resource, patient, file, rule):
        self.checked[rule["id"]] += 1
        if patient is None:
            self.skipped[rule["id"]] += 1
            self.issue(
                rule,
                file,
                resource,
                "Patient context unavailable for chronology",
                severity="warning",
            )
            return
        birth = self.parsed_time(
            patient.get("birthDate"), rule, file, resource, "/Patient/birthDate"
        )
        death = self.parsed_time(
            patient.get("deceasedDateTime"), rule, file, resource, "/Patient/deceasedDateTime"
        )
        if resource["resourceType"] == "Patient":
            if birth and death and birth[0] > death[1]:
                self.issue(rule, file, resource, "Death precedes birth", "/deceasedDateTime")
            return
        period = resource.get("period", {})
        start = self.parsed_time(period.get("start"), rule, file, resource, "/period/start")
        end = self.parsed_time(period.get("end"), rule, file, resource, "/period/end")
        if start and end and start[0] > end[1]:
            self.issue(rule, file, resource, "Encounter ends before it starts", "/period")
        for key, moment in (("start", start), ("end", end)):
            if moment and birth and moment[1] < birth[0]:
                self.issue(rule, file, resource, "Encounter occurs before birth", "/period/" + key)
            if moment and death and moment[0] > death[1]:
                self.issue(
                    rule, file, resource, "Care encounter occurs after death", "/period/" + key
                )

    def patient_rule(self, resource, patient, file, rule):
        self.checked[rule["id"]] += 1
        if patient is None:
            self.skipped[rule["id"]] += 1
            self.issue(
                rule,
                file,
                resource,
                "Patient context unavailable for clinical rule",
                severity="warning",
            )
            return
        if rule["kind"] == "sex_code":
            if patient.get("gender") != rule["expected_gender"]:
                self.issue(
                    rule,
                    file,
                    resource,
                    "Administrative gender differs from the rule's expected context; review anatomy and clinical history",
                    "/Patient/gender",
                )
            return
        event = resource.get("onsetDateTime", resource.get("performedDateTime"))
        event = event or resource.get("onsetPeriod", resource.get("performedPeriod", {})).get(
            "start"
        )
        birth = self.parsed_time(
            patient.get("birthDate"), rule, file, resource, "/Patient/birthDate"
        )
        moment = self.parsed_time(event, rule, file, resource, "/onsetDateTime")
        if birth is None or moment is None:
            self.skipped[rule["id"]] += 1
            self.issue(
                rule, file, resource, "Age at event cannot be established", severity="warning"
            )
        elif _age(moment[1], birth[0]) < rule.get("min_age", -math.inf) or _age(
            moment[0], birth[1]
        ) > rule.get("max_age", math.inf):
            self.issue(
                rule,
                file,
                resource,
                "Age at event is outside the curated review bounds",
                "/onsetDateTime",
            )

    def quantity(self, resource, file, rule):
        for path, node in [("", resource)] + [
            ("/component/" + str(i), c) for i, c in enumerate(resource.get("component", []))
        ]:
            if not _coded(node, rule):
                continue
            self.checked[rule["id"]] += 1
            quantity = node.get("valueQuantity")
            if not quantity or "value" not in quantity:
                self.skipped[rule["id"]] += 1
                continue
            unit = quantity.get("code", quantity.get("unit"))
            if unit not in rule["units"] or quantity.get("comparator"):
                self.skipped[rule["id"]] += 1
                self.issue(
                    rule,
                    file,
                    resource,
                    "Quantity unit or comparator is outside this rule's coverage",
                    path + "/valueQuantity",
                    severity="warning",
                )
                continue
            value = quantity["value"]
            if (
                isinstance(value, bool)
                or not isinstance(value, (float, int))
                or not math.isfinite(value)
            ):
                self.issue(
                    rule,
                    file,
                    resource,
                    "Quantity requires a finite numeric value",
                    path + "/valueQuantity",
                )
            elif not rule.get("min", -math.inf) <= value <= rule.get("max", math.inf):
                self.issue(
                    rule,
                    file,
                    resource,
                    "Quantity is outside the rule bounds",
                    path + "/valueQuantity",
                )


def validate_directory(
    directory,
    locale=None,
    rules_files=(),
    input_format="auto",
    max_findings=1000,
    require_patients=None,
):
    from synthea import locale as locales

    root = Path(directory).resolve()
    if input_format not in ("auto", "bundles", "bulk") or max_findings < 0:
        raise PlausibilityError("Invalid input format or finding limit")
    if not root.is_dir():
        raise PlausibilityError("Validation input must be a directory")
    if locale is None and (root / "manifest.json").is_file():
        try:
            recorded = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
            value = recorded.get("locale")
            locale = value.get("code") if isinstance(value, dict) else value
        except (OSError, ValueError, AttributeError) as error:
            raise PlausibilityError(
                "Cannot infer locale from manifest; specify --locale"
            ) from error
    pack = locales.get(locale)
    rules, sources = load_rules(pack, rules_files)
    validator = Validator(rules, max_findings, load_prevalence_targets(pack, rules))
    base = root / "fhir" if (root / "fhir").is_dir() else root
    files = sorted(p for p in base.rglob("*.json") if p.name != "manifest.json")
    if input_format == "bulk" or (input_format == "auto" and not files):
        base = base / "bulk" if (base / "bulk").is_dir() else base
        files, mode = sorted(base.glob("*.ndjson")), "bulk"
    else:
        mode = "bundles"
    if not files:
        raise PlausibilityError("No FHIR " + mode + " files found")
    contexts, input_hashes = [], {}
    bulk_entries = []
    for path in files:
        if path.is_symlink() or any(p.is_symlink() for p in path.parents if p != root.parent):
            raise PlausibilityError("Validation does not follow input symlinks")
        name = path.relative_to(root).as_posix()
        raw = path.read_bytes()
        input_hashes[name] = hashlib.sha256(raw).hexdigest()
        try:

            def reject(value):
                raise ValueError("Non-finite JSON number: " + value)

            if mode == "bulk":
                for line in raw.splitlines():
                    if line.strip():
                        resource = json.loads(line, parse_constant=reject)
                        bulk_entries.append({"resource": resource})
            else:
                bundle = json.loads(raw, parse_constant=reject)
                if (
                    not isinstance(bundle, dict)
                    or bundle.get("resourceType") != "Bundle"
                    or not isinstance(bundle.get("entry"), list)
                ):
                    raise ValueError("Expected a FHIR Bundle with an entry array")
                contexts.append((name, *validator.context(bundle["entry"], name)))
        except (ValueError, UnicodeError) as error:
            validator.input_error(name, "Invalid FHIR input: " + str(error))
    if mode == "bulk":
        contexts.append(("bulk", *validator.context(bulk_entries, "bulk")))
    for file, resources, index in contexts:
        try:
            validator.check(resources, index, file)
        except (TypeError, AttributeError, KeyError) as error:
            validator.input_error(file, "Malformed FHIR field: " + str(error))
    validator.prevalence()
    if not validator.patients:
        validator.input_error("", "No Patients found; a complete patient dataset is required")
    if require_patients is not None and len(validator.patients) != require_patients:
        validator.input_error(
            "", f"Expected {require_patients} unique Patients; found {len(validator.patients)}"
        )
    if validator.dirty:
        validator.issue(
            {"id": "dirty-data-label", "severity": "warning"},
            "",
            {},
            "Input is explicitly labelled as intentionally dirty",
        )
    errors, warnings = validator.counts["error"], validator.counts["warning"]
    findings = (validator.findings["error"] + validator.findings["warning"])[:max_findings]
    return {
        "schema": "tietai.plausibility-report/v1",
        "locale": pack.code,
        "input_format": mode,
        "passed": errors == 0,
        "status": "fail" if errors else "pass_with_warnings" if warnings else "pass",
        "errors": errors,
        "warnings": warnings,
        "patients": len(validator.patients),
        "resource_occurrences": dict(sorted(validator.resources.items())),
        "code_coverage": {
            kind: {
                **dict(counts),
                "uncovered_codes": [
                    {"system": system, "code": code, "occurrences": count}
                    for (system, code), count in sorted(validator.uncovered[kind].items())
                ],
            }
            for kind, counts in validator.coverage.items()
        },
        "intentionally_dirty": validator.dirty,
        "rule_sources": sources,
        "input_sha256": input_hashes,
        "rules": [
            {
                **r,
                "checked": validator.checked[r["id"]],
                "skipped": validator.skipped[r["id"]],
                "findings": validator.rule_findings[r["id"]],
            }
            for r in rules
        ],
        "findings": findings,
        "findings_truncated": errors + warnings > len(findings),
        "scope": "Offline synthetic-record checks; not clinical certification, a terminology service, or full FHIR profile validation.",
    }
