"""Opt-in registration and data-quality errors, with deterministic ground truth."""

import copy
import csv
import hashlib
import json
import random
import re
import unicodedata
import uuid
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path

from synthea.export.dataset_manifest import encoded, inventory

SCHEMA = "tietai.dirty-data/v1"
PREFIX = "exporter.dirty_data."
OPERATIONS = (
    "name_typo",
    "name_transposition",
    "accent_stripping",
    "swapped_names",
    "birth_date_digit",
    "missing_identifiers",
    "postal_truncation",
    "inconsistent_sex",
    "unit_mixup",
    "timezone_shift",
)
TAG = {
    "system": "urn:tietai:synthea:data-quality",
    "code": "intentionally-dirty",
    "display": "Synthetic data with intentional errors; not a clean reference",
}
FIELDS = [
    "resource_type",
    "record_id",
    "true_patient_id",
    "duplicate_of",
    "provider_id",
    "perturbations",
]


def rng(seed, *parts):
    payload = json.dumps([seed, *parts], ensure_ascii=False).encode("utf-8")
    return random.Random(int.from_bytes(hashlib.sha256(payload).digest()[:8], "big"))


def rate(value):
    try:
        result = Decimal(str(value))
        if not result.is_finite() or not 0 <= result <= 1:
            raise ValueError
        return result
    except (InvalidOperation, ValueError):
        raise ValueError("Dirty-data rates must be finite numbers between 0 and 1") from None


def _name(resource, change):
    """Use the pack's actual name components; never split a double surname."""
    for name in resource.get("name", []):
        for index, value in enumerate(name.get("given", [])):
            new = change(value)
            if new != value:
                name["given"][index] = new
                name.pop("text", None)
                return True
        if name.get("family"):
            new = change(name["family"])
            if new != name["family"]:
                name["family"] = new
                name.pop("text", None)
                return True
    return False


def perturb(resource, operation, randomizer):
    """Mutate eligible structured fields; return whether a real change occurred."""
    patient = resource.get("resourceType") == "Patient"
    if operation == "name_typo" and patient:

        def typo(value):
            indices = [i for i, char in enumerate(value) if char.isalpha()]
            if not indices:
                return value
            i = randomizer.choice(indices)
            return value[:i] + value[i] + value[i:]

        return _name(resource, typo)
    if operation == "name_transposition" and patient:

        def transpose(value):
            indices = [
                i
                for i in range(len(value) - 1)
                if value[i].isalpha() and value[i + 1].isalpha() and value[i] != value[i + 1]
            ]
            if not indices:
                return value
            i = randomizer.choice(indices)
            return value[:i] + value[i + 1] + value[i] + value[i + 2 :]

        return _name(resource, transpose)
    if operation == "accent_stripping" and patient:
        changed = False
        for name in resource.get("name", []):
            for key in ("given", "family"):
                if key not in name:
                    continue
                values = name[key] if isinstance(name[key], list) else [name[key]]
                stripped = [
                    "".join(
                        c
                        for c in unicodedata.normalize("NFD", value)
                        if not unicodedata.combining(c)
                    )
                    for value in values
                ]
                if stripped != values:
                    name[key] = stripped if isinstance(name[key], list) else stripped[0]
                    name.pop("text", None)
                    changed = True
        return changed
    if operation == "swapped_names" and patient:
        for name in resource.get("name", []):
            if name.get("given") and name.get("family"):
                given, family = " ".join(name["given"]), name["family"]
                if given != family:
                    name["given"], name["family"] = [family], given
                    name.pop("text", None)
                    return True
    if operation == "birth_date_digit" and patient and resource.get("birthDate"):
        value = resource["birthDate"]
        candidates = []
        for i, char in enumerate(value):
            if char.isdigit():
                for digit in "0123456789":
                    candidate = value[:i] + digit + value[i + 1 :]
                    try:
                        date.fromisoformat(candidate)
                    except ValueError:
                        continue
                    if candidate != value:
                        candidates.append(candidate)
        if candidates:
            resource["birthDate"] = randomizer.choice(candidates)
            return True
    if operation == "missing_identifiers" and patient and resource.get("identifier"):
        resource.pop("identifier")
        return True
    if operation == "postal_truncation" and patient:
        for address in resource.get("address", []):
            value = address.get("postalCode", "")
            if len(value) > 1:
                address["postalCode"] = value[:-1]
                return True
    if operation == "inconsistent_sex" and patient:
        if resource.get("gender") in ("male", "female"):
            resource["gender"] = "female" if resource["gender"] == "male" else "male"
            return True
    if operation == "unit_mixup" and resource.get("resourceType") == "Observation":
        quantities = [resource.get("valueQuantity", {})]
        quantities += [c.get("valueQuantity", {}) for c in resource.get("component", [])]
        changed = False
        for quantity in quantities:
            unit = quantity.get("code", quantity.get("unit"))
            if unit in ("mg/dL", "mmol/L") and "value" in quantity:
                # Intentionally wrong: relabel the unit without converting the value.
                quantity["code"] = quantity["unit"] = "mmol/L" if unit == "mg/dL" else "mg/dL"
                changed = True
        return changed
    if operation == "timezone_shift":
        changed = False
        delta = randomizer.choice((-2, 2))

        def shift(node):
            nonlocal changed
            if isinstance(node, dict):
                return {key: shift(value) for key, value in node.items()}
            if isinstance(node, list):
                return [shift(value) for value in node]
            if isinstance(node, str) and re.fullmatch(
                r"\d{4}-\d{2}-\d{2}T[^ ]+(?:Z|[+-]\d{2}:\d{2})", node
            ):
                try:
                    moment = datetime.fromisoformat(node.replace("Z", "+00:00"))
                    offset = moment.utcoffset() + timedelta(hours=delta)
                    if abs(offset.total_seconds()) > 14 * 3600:
                        offset = moment.utcoffset() - timedelta(hours=delta)
                    # Keep the wall clock; corrupt the offset, changing the instant.
                    changed = True
                    return moment.replace(tzinfo=timezone(offset)).isoformat()
                except ValueError:
                    pass
            return node

        result = shift(resource)
        resource.clear()
        resource.update(result)
        return changed
    return False


def _tag(resource):
    tags = resource.setdefault("meta", {}).setdefault("tag", [])
    if TAG not in tags:
        tags.append(dict(TAG))


def _write(path, value):
    with path.open("w", encoding="utf-8", newline="\n") as stream:
        stream.write(encoded(value))


class DirtyDataInjector:
    def __init__(self, config, base_dir, locale=None):
        self.root = Path(base_dir) / "dirty"
        self.locale = getattr(locale, "code", None) or config.get("generate.locale", "us")
        raw_seed = config.get(PREFIX + "seed", 0)
        if isinstance(raw_seed, bool) or not re.fullmatch(r"-?\d+", str(raw_seed)):
            raise ValueError("Dirty-data seed must be an integer")
        self.seed = int(raw_seed)
        self.rates = {
            name: rate(config.get(PREFIX + name, 0))
            for name in (*OPERATIONS, "duplicate_registration")
        }
        self.previous = None

    def begin(self):
        """Invalidate a prior owned success marker; preserve unrelated files."""
        self.previous = None
        if self.root.is_symlink():
            raise ValueError("Dirty-data output directory cannot be a symlink")
        if self.root.exists():
            manifest = self.root / "manifest.json"
            try:
                previous = json.loads(manifest.read_text(encoding="utf-8"))
                files = inventory(self.root)
                expected = set(previous["outputs"]) | {"manifest.json"}
                if previous.get("schema") != SCHEMA or set(files) != expected:
                    raise ValueError
            except (OSError, KeyError, TypeError, ValueError):
                raise ValueError(
                    "Existing dirty/ is not an intact owned dataset; use a new output directory"
                ) from None
            manifest.unlink()
            self.previous = inventory(self.root)

    def write(self, stage):
        paths, organizations, originals = {}, {}, {}
        provider_ids = set()
        for path in sorted(Path(stage).glob("*.json")):
            bundle = json.loads(path.read_text(encoding="utf-8")).get("dirty_bundle")
            if bundle is None:
                continue
            patients = [
                e["resource"] for e in bundle["entry"] if e["resource"]["resourceType"] == "Patient"
            ]
            if len(patients) != 1 or patients[0]["id"] in paths:
                raise ValueError("Dirty-data input requires one unique Patient per bundle")
            patient = patients[0]
            paths[patient["id"]] = path
            organizations.update(
                {
                    e["resource"]["id"]: e["resource"]
                    for e in bundle["entry"]
                    if e["resource"]["resourceType"] == "Organization"
                }
            )
            references = [patient.get("managingOrganization", {}).get("reference", "")]
            references.extend(
                e["resource"].get("serviceProvider", {}).get("reference", "")
                for e in bundle["entry"]
                if e["resource"]["resourceType"] == "Encounter"
            )
            providers = [
                ref.rsplit("/", 1)[-1].removeprefix("urn:uuid:") for ref in references if ref
            ]
            provider_ids.update(providers)
            originals[patient["id"]] = providers[0] if providers else ""
        # Payer organizations are not registration sites. Only use organizations
        # actually referenced as care providers in the source population.
        organizations = {key: value for key, value in organizations.items() if key in provider_ids}
        count = int(
            (self.rates["duplicate_registration"] * len(paths)).to_integral_value(
                rounding=ROUND_HALF_UP
            )
        )
        selected = set(
            sorted(paths, key=lambda pid: (rng(self.seed, pid, "selection").random(), pid))[:count]
        )
        output = Path(stage) / "dirty-output"
        (output / "fhir").mkdir(parents=True)
        counts = Counter()
        with (output / "linkage.csv").open("w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=FIELDS, lineterminator="\n")
            writer.writeheader()
            for pid, path in sorted(paths.items()):
                bundle = json.loads(path.read_text(encoding="utf-8"))["dirty_bundle"]
                patient = next(
                    e["resource"]
                    for e in bundle["entry"]
                    if e["resource"]["resourceType"] == "Patient"
                )
                original = copy.deepcopy(patient)
                entries = []
                for entry in bundle["entry"]:
                    resource = entry["resource"]
                    changes = self._perturb(resource)
                    # All resources carry the same label; the tag does not reveal which changed.
                    _tag(resource)
                    entries.append({"fullUrl": entry["fullUrl"], "resource": resource})
                    if changes or resource["resourceType"] == "Patient":
                        self._link(writer, resource, pid, originals[pid], changes)
                        counts.update(changes)
                collection = {"resourceType": "Bundle", "type": "collection", "entry": entries}
                _tag(collection)
                _write(output / "fhir" / (pid + ".json"), collection)
                if pid in selected:
                    duplicate = original
                    duplicate["id"] = str(
                        uuid.uuid5(uuid.NAMESPACE_URL, f"synthea:dirty:{self.seed}:{pid}")
                    )
                    duplicate["identifier"] = [
                        {
                            "system": "urn:tietai:synthea:dirty-registration",
                            "value": duplicate["id"],
                        }
                    ]
                    alternatives = sorted(set(organizations) - {originals[pid]})
                    if alternatives:
                        organization = copy.deepcopy(
                            organizations[rng(self.seed, pid, "provider").choice(alternatives)]
                        )
                    else:
                        organization = {
                            "resourceType": "Organization",
                            "id": str(
                                uuid.uuid5(
                                    uuid.NAMESPACE_URL,
                                    "synthea:dirty:registration-site:" + originals[pid],
                                )
                            ),
                            "name": "Synthetic duplicate registration site",
                            "active": True,
                        }
                    duplicate["managingOrganization"] = {
                        "reference": "urn:uuid:" + organization["id"]
                    }
                    changes = self._perturb(duplicate)
                    # Every duplicate has demographic drift, even with all other rates at zero.
                    if not perturb(duplicate, "name_typo", rng(self.seed, pid, "duplicate-drift")):
                        duplicate["name"] = [
                            {"given": ["Synthetic"], "family": "Registration error"}
                        ]
                    changes = sorted(set(changes) | {"duplicate_registration", "name_typo"})
                    duplicate.pop("text", None)
                    for resource in (duplicate, organization):
                        _tag(resource)
                    collection = {
                        "resourceType": "Bundle",
                        "type": "collection",
                        "entry": [
                            {"fullUrl": "urn:uuid:" + r["id"], "resource": r}
                            for r in (duplicate, organization)
                        ],
                    }
                    _tag(collection)
                    _write(output / "fhir" / (duplicate["id"] + ".json"), collection)
                    self._link(writer, duplicate, pid, organization["id"], changes, pid)
                    counts.update(changes)
        manifest = {
            "schema": SCHEMA,
            "intentionally_dirty": True,
            "locale": self.locale,
            "seed": self.seed,
            "rates": {k: str(v) for k, v in self.rates.items()},
            "source_patients": len(paths),
            "duplicate_patients": count,
            "output_patients": len(paths) + count,
            "perturbations": dict(sorted(counts.items())),
            "linkage": "linkage.csv",
            "fhir": "fhir/",
            "outputs": inventory(output),
        }
        _write(output / "manifest.json", manifest)
        backup = Path(stage) / "dirty-previous"
        if self.root.exists():
            if self.previous is None or inventory(self.root) != self.previous:
                raise ValueError(
                    "Dirty-data output changed during generation; refusing to overwrite"
                )
            self.root.rename(backup)
        try:
            output.rename(self.root)
        except BaseException:
            if backup.exists():
                backup.rename(self.root)
            raise

    def _perturb(self, resource):
        changes = []
        for operation in OPERATIONS:
            randomizer = rng(self.seed, resource["resourceType"], resource["id"], operation)
            if randomizer.random() < self.rates[operation] and perturb(
                resource, operation, randomizer
            ):
                changes.append(operation)
        if changes and resource["resourceType"] == "Patient":
            resource.pop("text", None)
        return changes

    @staticmethod
    def _link(writer, resource, pid, provider, changes, duplicate_of=""):
        writer.writerow(
            dict(
                resource_type=resource["resourceType"],
                record_id=resource["id"],
                true_patient_id=pid,
                duplicate_of=duplicate_of,
                provider_id=provider,
                perturbations=";".join(changes),
            )
        )
