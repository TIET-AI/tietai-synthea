"""
FHIR exporter for Synthea.

This module exports patient data in FHIR R4 format.
"""

from pathlib import Path
from typing import Dict, Any, Optional, List, TYPE_CHECKING
from datetime import datetime, timezone
import base64
import hashlib
import json
import uuid

from synthea.export.exporter import PatientExporter
from synthea.export import profiles
from synthea.export.terminology import system_uri, ucum_code

if TYPE_CHECKING:
    from synthea.world.person import Person
    from synthea.helpers.config import Config
    from synthea.world.health_record import HealthRecord, Encounter, Condition, Medication, Procedure, Observation


#: GMF time units mapped to the UCUM codes FHIR timing expects.
_PERIOD_UNITS = {
    'seconds': 's', 'second': 's',
    'minutes': 'min', 'minute': 'min',
    'hours': 'h', 'hour': 'h',
    'days': 'd', 'day': 'd',
    'weeks': 'wk', 'week': 'wk',
    'months': 'mo', 'month': 'mo',
    'years': 'a', 'year': 'a',
}


#: Encounter class, as the modules name it, mapped to the ActCode value FHIR
#: requires. The enum name upper-cased ("AMBULATORY") is not an ActCode and no
#: server will accept it.
ACT_CODES = {
    'ambulatory': ('AMB', 'ambulatory'),
    'wellness': ('AMB', 'ambulatory'),
    'outpatient': ('AMB', 'ambulatory'),
    'urgentcare': ('AMB', 'ambulatory'),
    'emergency': ('EMER', 'emergency'),
    'inpatient': ('IMP', 'inpatient encounter'),
    'snf': ('IMP', 'inpatient encounter'),
    'hospice': ('HH', 'home health'),
    'home': ('HH', 'home health'),
    'virtual': ('VR', 'virtual'),
}

ACT_CODE_SYSTEM = 'http://terminology.hl7.org/CodeSystem/v3-ActCode'
OBSERVATION_CATEGORY_SYSTEM = (
    'http://terminology.hl7.org/CodeSystem/observation-category')
CONDITION_CATEGORY_SYSTEM = (
    'http://terminology.hl7.org/CodeSystem/condition-category')

#: The only Observation categories FHIR defines. Anything else is reported as
#: `exam`, because an unrecognised category code is invalid.
OBSERVATION_CATEGORIES = {
    'vital-signs', 'laboratory', 'imaging', 'survey', 'exam', 'procedure',
    'therapy', 'activity', 'social-history',
}

US_CORE = 'http://hl7.org/fhir/us/core/StructureDefinition/'
US_CORE_PROFILES = {
    'Patient': US_CORE + 'us-core-patient',
    'Encounter': US_CORE + 'us-core-encounter',
    'Condition': US_CORE + 'us-core-condition-problems-health-concerns',
    'Observation': US_CORE + 'us-core-observation-lab',
    'Procedure': US_CORE + 'us-core-procedure',
    'MedicationRequest': US_CORE + 'us-core-medicationrequest',
    'Immunization': US_CORE + 'us-core-immunization',
    'Organization': US_CORE + 'us-core-organization',
    'Practitioner': US_CORE + 'us-core-practitioner',
    'PractitionerRole': US_CORE + 'us-core-practitionerrole',
    'Location': US_CORE + 'us-core-location',
    'DocumentReference': US_CORE + 'us-core-documentreference',
    'AllergyIntolerance': US_CORE + 'us-core-allergyintolerance',
    'CarePlan': US_CORE + 'us-core-careplan',
    'CareTeam': US_CORE + 'us-core-careteam',
    'DiagnosticReport': US_CORE + 'us-core-diagnosticreport-lab',
    'Goal': US_CORE + 'us-core-goal',
    'Provenance': US_CORE + 'us-core-provenance',
}

US_CORE_VITAL_SIGNS = 'http://hl7.org/fhir/StructureDefinition/vitalsigns'


def _observation_category(observation) -> str:
    """A category code FHIR recognises; anything else becomes `exam`."""
    category = getattr(observation, 'category', None)
    return category if category in OBSERVATION_CATEGORIES else 'exam'


def _act_code(encounter) -> Dict[str, str]:
    """The ActCode for an encounter class.

    The enum name upper-cased ("AMBULATORY") is not an ActCode value and no
    server accepts it.
    """
    code, display = ACT_CODES.get(encounter.encounter_class.value, ('AMB', 'ambulatory'))
    return {"system": ACT_CODE_SYSTEM, "code": code, "display": display}


def prune(node: Any) -> Any:
    """Drop every null from a structure.

    FHIR has no null: an absent value is an absent field. An open encounter's
    `period.end` used to serialise as JSON null, which makes it invalid.
    """
    if isinstance(node, dict):
        return {k: prune(v) for k, v in node.items() if v is not None}
    if isinstance(node, list):
        return [prune(v) for v in node if v is not None]
    return node


def fhir_datetime(value) -> Optional[str]:
    """An ISO timestamp with a timezone, as FHIR requires.

    A dateTime carrying a time must carry an offset too. Simulation times are
    naive, so they are stamped UTC rather than left ambiguous.
    """
    if value is None:
        return None
    if getattr(value, 'tzinfo', None) is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


def coding(raw: Any) -> Dict[str, Any]:
    """A FHIR coding whose system is a URI.

    The modules write 'SNOMED-CT' and 'RxNorm'. Those are not URIs, so every
    code exported was correct and simultaneously unresolvable by any server.
    """
    if hasattr(raw, 'system'):
        system, code, display = raw.system, raw.code, raw.display
    elif isinstance(raw, dict):
        system, code, display = raw.get('system'), raw.get('code'), raw.get('display')
    else:
        return {'display': str(raw)}

    result = {'system': system_uri(system), 'code': str(code)}
    if display:
        result['display'] = display
    return result


def codings(items) -> List[Dict[str, Any]]:
    return [coding(item) for item in (items or [])]


def quantity(value, unit) -> Dict[str, Any]:
    """A FHIR Quantity whose `code` is a UCUM symbol, not a display unit."""
    result: Dict[str, Any] = {'value': value}
    ucum = ucum_code(unit)
    if unit:
        result['unit'] = str(unit)
    if ucum:
        result['system'] = 'http://unitsofmeasure.org'
        result['code'] = ucum
    return result


def _stable_uuid(namespace: str, value: str) -> str:
    """A reproducible UUID for a thing that has an id but not a UUID.

    Payers, facilities and clinicians come from CSV rows, so their identifiers
    are not UUIDs, and FHIR's `urn:uuid:` references need one. Deriving it from
    the id keeps the same payer or facility the same resource across every
    patient in a run.
    """
    digest = hashlib.sha256(f"{namespace}:{value}".encode('utf-8')).digest()
    return str(uuid.UUID(bytes=digest[:16], version=4))


def _organization_uuid(provider) -> str:
    return _stable_uuid('organization', provider.id)


def _note_uuid(encounter) -> str:
    return _stable_uuid('note', encounter.id)


def _location_uuid(provider) -> str:
    return _stable_uuid('location', provider.id)


def _practitioner_uuid(clinician) -> str:
    return _stable_uuid('practitioner', clinician.id)


def _practitioner_role_uuid(clinician) -> str:
    return _stable_uuid('practitioner-role', clinician.id)


def _facility_address(provider, country: str = 'US') -> Dict[str, Any]:
    return {
        "line": [provider.address] if provider.address else None,
        "city": provider.city or None,
        "state": provider.state or None,
        "postalCode": provider.zip_code or None,
        "country": country,
    }


#: Coverage kind mapped to the ActCode FHIR wants on Coverage.type.
COVERAGE_TYPES = {
    'medicare': 'PUBLICPOL',
    'medicaid': 'PUBLICPOL',
    'private': 'HIP',
    'public': 'PUBLICPOL',
    'none': 'PUBLICPOL',
}


def _money(amount, currency: str = 'USD') -> Dict[str, Any]:
    """A FHIR Money value, in the locale's currency."""
    return {"value": round(float(amount or 0.0), 2), "currency": currency}


def _adjudication(code: str, amount, currency: str = 'USD') -> Dict[str, Any]:
    return {
        "category": {"coding": [{
            "system": "http://terminology.hl7.org/CodeSystem/adjudication",
            "code": code,
        }]},
        "amount": _money(amount, currency),
    }


def _coverage_index(person, coverage) -> int:
    """Which coverage period this claim falls under.

    The claim must reference a Coverage that is in the bundle, so the index is
    resolved against the patient's own history rather than invented.
    """
    history = person.attributes.get('coverage_history') or []
    for index, candidate in enumerate(history):
        if candidate is coverage:
            return index
    return 0


def _payer_uuid(payer) -> str:
    return _stable_uuid('payer', payer.id)


def _coverage_uuid(person, index: int) -> str:
    return _stable_uuid('coverage', f"{person.id}:{index}")


def _claim_uuid(encounter) -> str:
    return _stable_uuid('claim', encounter.id)


def _eob_uuid(encounter) -> str:
    return _stable_uuid('eob', encounter.id)
def _goal_uuid(careplan, index: int) -> str:
    return _stable_uuid('goal', f"{careplan.id}:{index}")


def _care_team_uuid(careplan) -> str:
    return _stable_uuid('care-team', careplan.id)


def _self_pay(person, encounters) -> Any:
    """A self-pay coverage period spanning the encounters that were priced.

    Used only when a patient has costs and no coverage history, so that the
    Coverage a claim references is always present in the bundle.
    """
    from synthea.world.payer import Coverage

    start = min(encounter.time for encounter in encounters)
    return Coverage(plan=None, start=start, kind='none')


def _record_end(person) -> Any:
    """When the record was last written to.

    Not `datetime.now()`: the export is reproducible from a seed, and a
    wall-clock timestamp made two runs of the same population differ. The
    latest time in the record is both deterministic and the honest answer to
    "when was this assembled".
    """
    times = [entry.time for entry in person.record.encounters]
    times += [getattr(entry, 'end_time', None)
              for entry in person.record.encounters]
    latest = max((time for time in times if time is not None), default=None)
    return latest or person.attributes.get('birth_date')


def _close_references(entries, pool):
    """Add anything the chosen entries reference, so the document stands alone.

    A Composition that points at an Organization the reader does not have is a
    broken document, and the reader finds out at read time rather than here.
    """
    chosen = {entry['fullUrl']: entry for entry in entries}
    available = {entry['fullUrl']: entry for entry in pool}

    frontier = list(chosen)
    while frontier:
        entry = chosen[frontier.pop()]
        for reference in _references_in(entry['resource']):
            if reference in available and reference not in chosen:
                chosen[reference] = available[reference]
                frontier.append(reference)

    # Keep the pool's order: resources must still precede what references them.
    return [entry for entry in pool if entry['fullUrl'] in chosen]


def _references_in(node):
    """Every `urn:uuid:` reference inside a resource."""
    found = []
    if isinstance(node, dict):
        reference = node.get('reference')
        if isinstance(reference, str) and reference.startswith('urn:uuid:'):
            found.append(reference)
        for value in node.values():
            found.extend(_references_in(value))
    elif isinstance(node, list):
        for item in node:
            found.extend(_references_in(item))
    return found


def _composition_uuid(person) -> str:
    return _stable_uuid('composition', person.id)


def _required_sections(profile):
    """The sections this profile must emit even when empty."""
    from synthea.export.profiles import IPS_REQUIRED_SECTIONS

    if profile.code in ('ips', 'ehds'):
        return IPS_REQUIRED_SECTIONS
    return ()


def _provenance_uuid(person) -> str:
    return _stable_uuid('provenance', person.id)


def _device_identifier(device) -> str:
    """A device identifier derived from the record's own id."""
    return _stable_uuid('device-di', device.id).replace('-', '')[:14]


def _device_udi(device) -> str:
    """A UDI in the HRF shape, built from synthetic parts only."""
    identifier = _device_identifier(device)
    serial = _stable_uuid('device-serial', device.id).replace('-', '')[:10]
    return (f"(01){identifier}"
            f"(11){device.time.strftime('%y%m%d')}"
            f"(21){serial}")


#: The `category` an allergy falls into, from the code system it was written
#: in. A drug allergy coded in RxNorm is a medication allergy; anything else
#: the modules produce is a substance.
def _allergy_category(allergy) -> str:
    if not allergy.codes:
        return 'environment'
    system = str(allergy.codes[0].system or '').lower()
    if 'rxnorm' in system:
        return 'medication'
    display = str(allergy.codes[0].display or '').lower()
    if 'food' in display or 'peanut' in display or 'milk' in display:
        return 'food'
    return 'environment'


#: FHIR criticality is a three-value code, not the module's severity word.
_CRITICALITY = {
    'mild': 'low',
    'moderate': 'low',
    'severe': 'high',
}


def _allergy_criticality(severity: str) -> str:
    return _CRITICALITY.get(str(severity).lower(), 'unable-to-assess')


def _version() -> str:
    """The generator's version, for the Provenance agent."""
    try:
        from importlib.metadata import version

        return version('pysynthea')
    except Exception:  # pragma: no cover - source checkout without metadata
        return 'unknown'


class FHIRExporter(PatientExporter):
    """Exports patients in FHIR R4 format."""
    
    def __init__(self, config: 'Config', base_dir: Path, locale=None):
        """
        Initialize FHIR exporter.
        
        Args:
            config: Configuration object
            base_dir: Base output directory
        """
        self.config = config
        self.base_dir = base_dir
        self.output_dir = base_dir / 'fhir'
        self.output_dir.mkdir(exist_ok=True)
        
        self.use_transaction_bundle = config.get_bool('exporter.fhir.transaction_bundle', True)
        # Which implementation guide this bundle is shaped for. Resolved
        # once: an explicit setting beats the locale's default, which beats
        # US Core.
        self.locale = locale
        self.profile = profiles.resolve(config, locale)

        # Conventions read from the pack; without one, the reference (US)
        # pack's, which is what this exporter wrote before packs existed.
        conventions = locale
        if conventions is None:
            from synthea import locale as locale_registry
            conventions = locale_registry.get()
        self.conventions = conventions
        self.country = conventions.country_code
        self.currency = conventions.currency

        # Kept because a great deal of code and configuration still asks the
        # question this way.
        self.use_us_core = self.profile.us_extensions
    
    def export(self, person: 'Person', time: int) -> Optional[str]:
        """Write this patient's bundle, or bundles."""
        if not hasattr(person, 'record') or not person.record:
            return None

        if self.profile.code == 'ehds':
            # EHDS consumers ask for a priority category, not for "a patient",
            # so each category is its own document rather than one bundle a
            # reader has to filter.
            return self._export_ehds(person)

        return self._write(self.create_bundle(person), self._filename(person))

    def _export_ehds(self, person: 'Person') -> Optional[str]:
        """One document per EHDS priority category."""
        from synthea.export.profiles import EHDS_CATEGORIES

        full = self.create_bundle(person)
        written = []

        for code, title, loinc, sections in EHDS_CATEGORIES:
            bundle = self._category_bundle(full, person, code, title, loinc,
                                           sections)
            if bundle is None:
                continue
            written.append(
                self._write(bundle, self._filename(person, suffix=code),
                            subdirectory=code))

        return written[0] if written else None

    def _category_bundle(self, full: Dict[str, Any], person: 'Person',
                         code: str, title: str, loinc: str,
                         sections) -> Optional[Dict[str, Any]]:
        """One priority category, carrying only what it needs.

        A category document holds the resources its sections reference, plus
        the Patient and anything those resources point at, so it stands alone
        rather than referring out to a bundle the consumer does not have.
        """
        wanted = {resource_type for _, _, types in sections
                  for resource_type in types}
        wanted.add('Patient')

        entries = [entry for entry in full['entry']
                   if entry['resource']['resourceType'] in wanted]

        clinical = [entry for entry in entries
                    if entry['resource']['resourceType'] != 'Patient']
        if not clinical:
            # Nothing to report in this category. An empty discharge report is
            # not a document, it is noise.
            return None

        entries = _close_references(entries, full['entry'])

        bundle = {
            "resourceType": "Bundle",
            "type": "document",
            "entry": entries,
        }

        composition = self.create_composition_entry(bundle, person,
                                                    sections=sections)
        composition['resource']['title'] = title
        composition['resource']['type'] = {"coding": [{
            "system": "http://loinc.org",
            "code": loinc,
            "display": title,
        }]}
        bundle['entry'].insert(0, composition)

        # The Composition's own author must travel with it too. Closing over
        # the clinical entries alone left it out whenever no entry in the
        # category happened to reference the same Organization.
        present = {entry['fullUrl'] for entry in bundle['entry']}
        bundle['entry'].extend(
            entry for entry in _close_references([composition], full['entry'])
            if entry['fullUrl'] not in present)

        return bundle

    def _filename(self, person: 'Person', suffix: str = '') -> str:
        tail = f"_{suffix}" if suffix else ''
        if self.config.get_bool('exporter.use_uuid_filenames', False):
            return f"{person.id}{tail}.json"

        first_name = person.attributes.get('first_name', 'Unknown')
        last_name = person.attributes.get('last_name', 'Person')
        return f"{first_name}_{last_name}_{person.id[:8]}{tail}.json"

    def _write(self, bundle: Dict[str, Any], filename: str,
               subdirectory: str = '') -> str:
        directory = self.output_dir / subdirectory if subdirectory else self.output_dir
        directory.mkdir(parents=True, exist_ok=True)

        filepath = directory / filename
        with open(filepath, 'w', encoding='utf-8') as handle:
            json.dump(bundle, handle, indent=2, default=str)

        return str(filepath)

    def _entry(self, resource_type: str, resource_id: str,
               resource: Dict[str, Any], vital_signs: bool = False) -> Dict[str, Any]:
        """Wrap a resource as a bundle entry: profiled, pruned, addressable.

        Every builder goes through here, so profile assignment and null pruning
        cannot be forgotten for a newly added resource type.
        """
        profile = self.profile.profile_for(resource_type, vital_signs)
        if profile:
            meta = resource.setdefault("meta", {})
            if not meta.get("profile"):
                meta["profile"] = [profile]

        entry = {
            "fullUrl": f"urn:uuid:{resource_id}",
            "resource": prune(resource),
        }
        if self.use_transaction_bundle:
            entry["request"] = {"method": "POST", "url": resource_type}
            if (resource_type in {'Patient', 'Organization', 'Practitioner'}
                    and self.config.get_bool('exporter.fhir.conditional_create', True)):
                from urllib.parse import urlencode
                identifiers = resource.get('identifier') or [{
                    'system': 'urn:tietai:synthea:resource-id', 'value': resource_id}]
                entry['resource']['identifier'] = identifiers
                identifier = identifiers[0]
                entry['request']['ifNoneExist'] = urlencode({
                    'identifier': identifier.get('system', '') + '|' + identifier['value']})
        return entry

    def _subject(self, person: 'Person') -> Dict[str, str]:
        return {"reference": f"urn:uuid:{person.uuid}"}

    def create_bundle(self, person: 'Person') -> Dict[str, Any]:
        """
        Create a FHIR bundle for a person.
        
        Args:
            person: The person to create bundle for
            
        Returns:
            FHIR bundle as dictionary
        """
        bundle = {
            "resourceType": "Bundle",
            "type": self._bundle_type(),
            "entry": []
        }
        
        # Add patient resource
        patient_entry = self.create_patient_entry(person)
        bundle["entry"].append(patient_entry)
        
        # Add encounters
        for encounter in person.record.encounters:
            encounter_entry = self.create_encounter_entry(encounter, person)
            bundle["entry"].append(encounter_entry)
        
        # Add conditions
        for condition in person.record.conditions:
            condition_entry = self.create_condition_entry(condition, person)
            bundle["entry"].append(condition_entry)
        
        # Add medications
        for medication in person.record.medications:
            medication_entry = self.create_medication_entry(medication, person)
            bundle["entry"].append(medication_entry)
        
        # Add procedures
        for procedure in person.record.procedures:
            procedure_entry = self.create_procedure_entry(procedure, person)
            bundle["entry"].append(procedure_entry)
        
        # Add observations
        for observation in person.record.observations:
            observation_entry = self.create_observation_entry(observation, person)
            bundle["entry"].append(observation_entry)

        # Add immunizations
        for immunization in getattr(person.record, 'immunizations', []):
            bundle["entry"].append(
                self.create_immunization_entry(immunization, person)
            )

        
        # Add imaging studies
        for study in getattr(person.record, 'imaging_studies', []):
            bundle['entry'].append(self.create_imaging_study_entry(study, person))

        for allergy in getattr(person.record, 'allergies', []):
            bundle['entry'].append(
                self.create_allergy_intolerance_entry(allergy, person))

        # A CarePlan references its Goals and its CareTeam, so those go in
        # first: a transaction bundle is processed in order, and a reference
        # to an entry that has not been created yet does not resolve.
        for careplan in getattr(person.record, 'careplans', []):
            for index, goal in enumerate(careplan.goals or []):
                bundle['entry'].append(
                    self.create_goal_entry(careplan, index, goal, person))
            bundle['entry'].append(self.create_care_team_entry(careplan, person))
            bundle['entry'].append(self.create_care_plan_entry(careplan, person))

        # Observations are already in the bundle, so a report can reference
        # them by id.
        for report in getattr(person.record, 'reports', []):
            bundle['entry'].append(
                self.create_diagnostic_report_entry(report, person))

        for device in getattr(person.record, 'devices', []):
            bundle['entry'].append(self.create_device_entry(device, person))

        for supply in getattr(person.record, 'supplies', []):
            bundle['entry'].append(
                self.create_supply_delivery_entry(supply, person))

        self._add_care_team(bundle, person)
        self._add_financial(bundle, person)
        self._add_notes(bundle, person)
        if (self.config.get_bool('exporter.companions.ecg', False)
                or self.config.get_bool('exporter.companions.dicom', False)):
            from synthea.export.companions import fhir_entries
            bundle['entry'].extend(fhir_entries(self, person))
        bundle['entry'].append(self.create_provenance_entry(bundle, person))

        if self.profile.composition:
            # A document is led by its Composition: FHIR requires it to be the
            # first entry, and a reader treats entry[0] as the index.
            bundle["entry"].insert(
                0, self.create_composition_entry(bundle, person))

        return bundle
    
    def create_patient_entry(self, person: 'Person') -> Dict[str, Any]:
        """Create a FHIR Patient resource entry."""
        patient = {
            "resourceType": "Patient",
            "id": person.uuid,
            # _entry assigns meta.profile from the selected profile.
            "meta": {},
            "identifier": self._identifiers(person),
            "active": person.alive,
            "name": self._names(person),
            "gender": {"M": "male", "F": "female"}.get(person.gender, "unknown"),
            "birthDate": person.birth_date.strftime('%Y-%m-%d') if person.birth_date else None,
        }
        
        # Add death information if applicable
        if not person.alive and person.death_date:
            patient["deceasedDateTime"] = fhir_datetime(person.death_date)
        
        # Add address
        address = {
            "use": "home",
            "city": person.attributes.get('city', 'Unknown'),
            "state": person.attributes.get('state', 'Unknown'),
            # A pack that formats its own postal code wins over the one the
            # geography drew.
            "postalCode": (person.attributes.get('postal_code')
                           or person.attributes.get('zip_code', '00000')),
            "country": self.country,
        }
        if person.attributes.get('address'):
            address["line"] = [person.attributes['address']]
        latitude = person.attributes.get('latitude')
        longitude = person.attributes.get('longitude')
        if latitude is not None and longitude is not None:
            address["extension"] = [{
                "url": "http://hl7.org/fhir/StructureDefinition/geolocation",
                "extension": [
                    {"url": "latitude", "valueDecimal": latitude},
                    {"url": "longitude", "valueDecimal": longitude},
                ],
            }]
        patient["address"] = [address]

        telecom = []
        if person.attributes.get('telephone'):
            telecom.append({"system": "phone", "value": person.attributes['telephone'],
                            "use": "home"})
        if person.attributes.get('email'):
            telecom.append({"system": "email", "value": person.attributes['email'],
                            "use": "home"})
        if telecom:
            patient["telecom"] = telecom

        marital = person.attributes.get('marital_status')
        if marital:
            patient["maritalStatus"] = {"coding": [{
                "system": "http://terminology.hl7.org/CodeSystem/v3-MaritalStatus",
                "code": marital.get('code'),
                "display": marital.get('display'),
            }]}

        language = person.attributes.get('language_code')
        if not language and getattr(self.conventions, 'language', None):
            from synthea.world.identity import LanguageCodes
            language = LanguageCodes.for_code(self.conventions.language)
        if language:
            patient["communication"] = [{"language": {"coding": [{
                "system": language.get('system', 'urn:ietf:bcp:47'),
                "code": language.get('code'),
                "display": language.get('display'),
            }]}}]
        
        # Race and ethnicity are US Core extensions using OMB categories.
        # Emitting them for a locale that does not record race would be
        # inventing data, so both the profile and the locale must want them.
        records_race = True
        if self.locale is not None:
            records_race = bool(getattr(self.locale, 'race_categories', ()))

        if self.profile.us_extensions and records_race:
            patient["extension"] = []
            
            # Race extension
            race_ext = {
                "url": "http://hl7.org/fhir/us/core/StructureDefinition/us-core-race",
                "extension": [
                    {
                        "url": "ombCategory",
                        "valueCoding": {
                            "system": "urn:oid:2.16.840.1.113883.6.238",
                            "code": self._map_race_code(person.race),
                            "display": person.race
                        }
                    },
                    {
                        "url": "text",
                        "valueString": person.race
                    }
                ]
            }
            patient["extension"].append(race_ext)
            
            # Ethnicity extension
            ethnicity_ext = {
                "url": "http://hl7.org/fhir/us/core/StructureDefinition/us-core-ethnicity",
                "extension": [
                    {
                        "url": "ombCategory",
                        "valueCoding": {
                            "system": "urn:oid:2.16.840.1.113883.6.238",
                            "code": "2186-5" if person.ethnicity == "non_hispanic" else "2135-2",
                            "display": "Not Hispanic or Latino" if person.ethnicity == "non_hispanic" else "Hispanic or Latino"
                        }
                    },
                    {
                        "url": "text",
                        "valueString": person.ethnicity
                    }
                ]
            }
            patient["extension"].append(ethnicity_ext)

            patient["extension"].append({
                "url": US_CORE + "us-core-birthsex",
                "valueCode": person.gender if person.gender in ('M', 'F') else 'UNK',
            })
        
        return self._entry("Patient", person.uuid, patient)
    
    def create_encounter_entry(self, encounter: 'Encounter', person: 'Person') -> Dict[str, Any]:
        """Create a FHIR Encounter resource entry."""
        encounter_resource = {
            "resourceType": "Encounter",
            "id": encounter.id,
            "status": "finished" if encounter.end_time else "in-progress",
            "class": _act_code(encounter),
            "type": [
                {
                    "coding": codings(encounter.codes)
                }
            ] if encounter.codes else [],
            "subject": {
                "reference": f"urn:uuid:{person.uuid}",
                "display": f"{person.attributes.get('first_name', '')} {person.attributes.get('last_name', '')}"
            },
            "period": {
                "start": fhir_datetime(encounter.time),
                "end": fhir_datetime(encounter.end_time) if encounter.end_time else None
            }
        }
        
        if encounter.reason:
            encounter_resource["reasonCode"] = [
                {
                    "text": encounter.reason
                }
            ]
        
        provider = getattr(encounter, 'provider', None)
        if provider is not None:
            encounter_resource['serviceProvider'] = {
                'reference': f'urn:uuid:{_organization_uuid(provider)}'
            }
            encounter_resource['location'] = [{'location': {
                'reference': f'urn:uuid:{_location_uuid(provider)}'
            }}]

        clinician = getattr(encounter, 'clinician', None)
        if clinician is not None:
            encounter_resource['participant'] = [{
                'type': [{'coding': [{
                    'system': 'http://terminology.hl7.org/CodeSystem/v3-ParticipationType',
                    'code': 'PPRF',
                    'display': 'primary performer',
                }]}],
                'individual': {
                    'reference': f'urn:uuid:{_practitioner_uuid(clinician)}'
                },
            }]

        return self._entry("Encounter", encounter.id, encounter_resource)
    
    def create_condition_entry(self, condition: 'Condition', person: 'Person') -> Dict[str, Any]:
        """Create a FHIR Condition resource entry."""
        condition_resource = {
            "resourceType": "Condition",
            "id": condition.id,
            "clinicalStatus": {
                "coding": [
                    {
                        "system": "http://terminology.hl7.org/CodeSystem/condition-clinical",
                        "code": "resolved" if condition.end_time else "active"
                    }
                ]
            },
            "verificationStatus": {
                "coding": [
                    {
                        "system": "http://terminology.hl7.org/CodeSystem/condition-ver-status",
                        "code": "confirmed"
                    }
                ]
            },
            "category": [{"coding": [{
                "system": CONDITION_CATEGORY_SYSTEM,
                "code": ("encounter-diagnosis" if condition.encounter
                         else "problem-list-item"),
            }]}],
            "code": {
                "coding": codings(condition.codes)
            } if condition.codes else {},
            "subject": {
                "reference": f"urn:uuid:{person.uuid}"
            },
            "onsetDateTime": fhir_datetime(condition.time)
        }
        
        if condition.end_time:
            condition_resource["abatementDateTime"] = fhir_datetime(condition.end_time)
        
        if condition.encounter:
            condition_resource["encounter"] = {
                "reference": f"urn:uuid:{condition.encounter.id}"
            }
        
        return self._entry("Condition", condition.id, condition_resource)
    
    def create_medication_entry(self, medication, person) -> Dict[str, Any]:
        """Create a MedicationRequest, or a MedicationAdministration.

        A drug handed to the patient during the visit is not a request for one:
        it is an administration. Exporting both as MedicationRequest, which is
        what happened before, misrepresents 145 states in the bundled modules.
        """
        if getattr(medication, 'administration', False):
            return self._medication_administration(medication, person)
        return self._medication_request(medication, person)

    def _medication_request(self, medication, person) -> Dict[str, Any]:
        at = (self.config.get('exporter.report.reference_date')
              or getattr(person, '_simulation_end', None) or _record_end(person))
        if isinstance(at, str):
            at = datetime.fromisoformat(at)
        stopped = medication.end_time is not None and (at is None or medication.end_time <= at)
        resource = {
            "resourceType": "MedicationRequest",
            "id": medication.id,
            "status": "stopped" if stopped else "active",
            "intent": "order",
            "medicationCodeableConcept": {
                "coding": codings(medication.codes)
            } if medication.codes else {},
            "subject": {"reference": f"urn:uuid:{person.uuid}"},
            "authoredOn": fhir_datetime(medication.time),
        }

        if medication.encounter:
            resource["encounter"] = {
                "reference": f"urn:uuid:{medication.encounter.id}"
            }

        self._add_reason(resource, medication)

        prescription = getattr(medication, 'prescription', None) or {}
        dosage = self._dosage_instruction(prescription)
        if medication.end_time:
            dosage = dosage or {"sequence": 1}
            dosage.setdefault("timing", {}).setdefault("repeat", {})["boundsPeriod"] = {
                "start": fhir_datetime(medication.time),
                "end": fhir_datetime(medication.end_time),
            }
        if dosage:
            resource["dosageInstruction"] = [dosage]

        dispense = self._dispense_request(prescription)
        if dispense:
            resource["dispenseRequest"] = dispense

        return self._entry("MedicationRequest", medication.id, resource)

    def _medication_administration(self, medication, person) -> Dict[str, Any]:
        resource = {
            "resourceType": "MedicationAdministration",
            "id": medication.id,
            "status": "completed",
            "medicationCodeableConcept": {
                "coding": codings(medication.codes)
            } if medication.codes else {},
            "subject": {"reference": f"urn:uuid:{person.uuid}"},
            "effectiveDateTime": fhir_datetime(medication.time),
        }

        if medication.encounter:
            resource["context"] = {
                "reference": f"urn:uuid:{medication.encounter.id}"
            }

        self._add_reason(resource, medication)

        return self._entry("MedicationAdministration", medication.id, resource)

    def _add_reason(self, resource: Dict[str, Any], medication) -> None:
        """Point at the condition being treated rather than naming it in text.

        `reason` used to be exported as the raw module state name in a free-text
        field, which no consumer could resolve to anything.
        """
        entry = getattr(medication, 'reason_entry', None)
        if entry is not None:
            resource["reasonReference"] = [{"reference": f"urn:uuid:{entry.id}"}]
        elif medication.reason:
            resource["reasonCode"] = [{"text": medication.reason}]

    @staticmethod
    def _dosage_instruction(prescription: Dict[str, Any]) -> Dict[str, Any]:
        """Turn a GMF prescription block into a FHIR dosageInstruction."""
        if not prescription:
            return {}

        dosage: Dict[str, Any] = {"sequence": 1}

        if prescription.get('as_needed'):
            dosage["asNeededBoolean"] = True

        detail = prescription.get('dosage') or {}
        amount = detail.get('amount')
        frequency = detail.get('frequency')
        period = detail.get('period')
        unit = detail.get('unit')

        if frequency and period and unit:
            dosage["timing"] = {"repeat": {
                "frequency": frequency,
                "period": period,
                "periodUnit": _PERIOD_UNITS.get(str(unit).lower(), 'd'),
            }}

        if amount:
            dosage["doseAndRate"] = [{"doseQuantity": {"value": amount}}]

        instructions = prescription.get('instructions')
        if instructions:
            dosage["additionalInstruction"] = [
                {"coding": [coding(instruction)]} for instruction in instructions
            ]

        return dosage if len(dosage) > 1 else {}

    @staticmethod
    def _dispense_request(prescription: Dict[str, Any]) -> Dict[str, Any]:
        """Refills and supply duration."""
        if not prescription:
            return {}

        dispense: Dict[str, Any] = {}

        refills = prescription.get('refills')
        if refills is not None:
            dispense["numberOfRepeatsAllowed"] = refills

        duration = prescription.get('duration')
        if duration and duration.get('quantity'):
            unit = str(duration.get('unit', 'days')).lower()
            dispense["expectedSupplyDuration"] = {
                "value": duration['quantity'],
                "unit": unit,
                "system": "http://unitsofmeasure.org",
                "code": _PERIOD_UNITS.get(unit, 'd'),
            }

        return dispense

    def create_imaging_study_entry(self, study, person) -> Dict[str, Any]:
        """Create a FHIR ImagingStudy resource entry."""
        series = []
        for index, definition in enumerate(study.series or [], start=1):
            instances = definition.get('instances') or []

            entry_series: Dict[str, Any] = {
                "uid": definition.get('uid'),
                "number": index,
                "numberOfInstances": len(instances),
            }
            if definition.get('modality') is not None:
                entry_series["modality"] = coding(definition['modality'])
            if definition.get('body_site') is not None:
                entry_series["bodySite"] = coding(definition['body_site'])

            entry_series["instance"] = [
                {
                    "uid": instance.get('uid'),
                    "number": position,
                    "title": instance.get('title'),
                    "sopClass": (
                        {"system": "urn:ietf:rfc:3986", "code": "urn:oid:1.2.840.10008.5.1.4.1.1.7"}
                        if self.config.get_bool('exporter.companions.dicom', False)
                        else coding(instance.get('sop_class'))
                    ),
                }
                for position, instance in enumerate(instances, start=1)
                if (instance.get('sop_class') is not None
                    or self.config.get_bool('exporter.companions.dicom', False))
            ]
            series.append(entry_series)

        resource = {
            "resourceType": "ImagingStudy",
            "id": study.id,
            "status": "available",
            "subject": {"reference": f"urn:uuid:{person.uuid}"},
            "started": fhir_datetime(study.time),
            "numberOfSeries": len(series),
            "numberOfInstances": sum(s.get("numberOfInstances", 0) for s in series),
            "series": series,
        }

        if study.dicom_uid:
            resource["identifier"] = [{
                "system": "urn:dicom:uid",
                "value": f"urn:oid:{study.dicom_uid}",
            }]

        if study.encounter:
            resource["encounter"] = {"reference": f"urn:uuid:{study.encounter.id}"}

        if study.procedure_code is not None:
            resource["procedureCode"] = [{"coding": [coding(study.procedure_code)]}]

        if self.config.get_bool('exporter.companions.dicom', False):
            from synthea.export.companions import link
            resource['extension'] = [
                link(person, 'dicom', instance['uid'])
                for definition in study.series
                for instance in definition.get('instances', [])
            ]

        return self._entry("ImagingStudy", study.id, resource)

    def create_procedure_entry(self, procedure: 'Procedure', person: 'Person') -> Dict[str, Any]:
        """Create a FHIR Procedure resource entry."""
        procedure_resource = {
            "resourceType": "Procedure",
            "id": procedure.id,
            "status": "completed",
            "code": {
                "coding": codings(procedure.codes)
            } if procedure.codes else {},
            "subject": {
                "reference": f"urn:uuid:{person.uuid}"
            },
            "performedDateTime": fhir_datetime(procedure.time)
        }
        
        if procedure.encounter:
            procedure_resource["encounter"] = {
                "reference": f"urn:uuid:{procedure.encounter.id}"
            }
        
        if procedure.reason:
            procedure_resource["reasonCode"] = [
                {
                    "text": procedure.reason
                }
            ]

        if self.config.get_bool('exporter.companions.ecg', False):
            from synthea.export.companions import is_ecg, link
            if is_ecg(procedure):
                procedure_resource['extension'] = [link(person, 'ecg', procedure.id)]
        
        return self._entry("Procedure", procedure.id, procedure_resource)
    
    def create_observation_entry(self, observation: 'Observation', person: 'Person') -> Dict[str, Any]:
        """Create a FHIR Observation resource entry."""
        observation_resource = {
            "resourceType": "Observation",
            "id": observation.id,
            "status": "final",
            "category": [{"coding": [{
                "system": OBSERVATION_CATEGORY_SYSTEM,
                "code": _observation_category(observation),
            }]}],
            "code": {
                "coding": codings(observation.codes)
            } if observation.codes else {},
            "subject": {
                "reference": f"urn:uuid:{person.uuid}"
            },
            "effectiveDateTime": fhir_datetime(observation.time)
        }
        
        # A value is hard to use without the interval it is read against, and
        # without a high/low flag (#113). Both are standard R4 elements and
        # near-universal on a real report.
        interval = getattr(observation, 'reference_range', None)
        if interval and (interval.get('low') is not None
                         or interval.get('high') is not None):
            entry: Dict[str, Any] = {}
            if interval.get('low') is not None:
                entry["low"] = quantity(interval['low'], interval.get('unit'))
            if interval.get('high') is not None:
                entry["high"] = quantity(interval['high'], interval.get('unit'))
            observation_resource["referenceRange"] = [entry]

        flag = getattr(observation, 'interpretation', None)
        if flag:
            code, display = flag
            observation_resource["interpretation"] = [{"coding": [{
                "system": "http://terminology.hl7.org/CodeSystem/v3-ObservationInterpretation",
                "code": code,
                "display": display,
            }]}]

        # Panels (blood pressure) carry their parts as components rather than
        # a single value.
        components = getattr(observation, 'components', None)
        if components:
            observation_resource["component"] = [
                {
                    "code": {"coding": [coding(code)]},
                    "valueQuantity": quantity(value, unit),
                }
                for code, value, unit in components
            ]

        # Add value based on type. A coded value is a CodeableConcept, which
        # wraps a list of codings; assigning the raw code dict produced a
        # Coding where a CodeableConcept belongs, and left the module's short
        # system name ('SNOMED-CT') in place of a URI.
        value = observation.value
        if value is not None:
            if isinstance(value, bool):
                observation_resource["valueBoolean"] = value
            elif isinstance(value, (int, float)):
                observation_resource["valueQuantity"] = quantity(
                    value, observation.unit)
            elif isinstance(value, dict) or hasattr(value, 'system'):
                observation_resource["valueCodeableConcept"] = {
                    "coding": [coding(value)]}
            else:
                observation_resource["valueString"] = str(value)
        
        if observation.encounter:
            observation_resource["encounter"] = {
                "reference": f"urn:uuid:{observation.encounter.id}"
            }
        
        return self._entry("Observation", observation.id, observation_resource, vital_signs=(_observation_category(observation) == 'vital-signs'))
    
    # ------------------------------------------------------------------
    # Patient identity
    # ------------------------------------------------------------------

    def _identifiers(self, person: 'Person') -> List[Dict[str, Any]]:
        """Every identifier the patient carries, typed, as the pack declares.

        The generator's own patient id comes first so a bundle can always be
        matched back to the run that produced it. The rest come from the
        locale pack's identifier schemes, in its export order.
        """
        identifiers = [{
            "system": "https://github.com/TIET-AI/tietai-synthea",
            "value": person.id,
        }]

        for scheme in self.conventions.ordered_identifiers():
            value = person.attributes.get(scheme.key)
            if not value:
                continue
            identifiers.append({
                "type": {"coding": [{
                    "system": scheme.type_system,
                    "code": scheme.type_code,
                    "display": scheme.type_display,
                }]},
                "system": scheme.system,
                "value": str(value),
            })

        return identifiers

    def _names(self, person: 'Person') -> List[Dict[str, Any]]:
        """Official name, plus a maiden name when the patient has one."""
        given = person.attributes.get('first_name')
        family = person.attributes.get('last_name')

        official: Dict[str, Any] = {"use": "official"}
        official["family"] = family if family else "Unknown"
        official["given"] = [given] if given else ["Unknown"]
        if person.attributes.get('name_prefix'):
            official["prefix"] = [person.attributes['name_prefix']]

        names = [official]

        maiden = person.attributes.get('maiden_name')
        if maiden:
            names.append({
                "use": "maiden",
                "family": maiden,
                "given": [given] if given else ["Unknown"],
            })

        return names

    def create_immunization_entry(self, immunization, person: 'Person') -> Dict[str, Any]:
        """Create a FHIR Immunization resource entry."""
        resource = {
            "resourceType": "Immunization",
            "id": immunization.id,
            "status": "completed",
            "vaccineCode": {
                "coding": codings(immunization.codes)
            } if immunization.codes else {},
            "patient": {"reference": f"urn:uuid:{person.uuid}"},
            "occurrenceDateTime": fhir_datetime(immunization.time),
            "primarySource": True,
        }

        if immunization.encounter:
            resource["encounter"] = {
                "reference": f"urn:uuid:{immunization.encounter.id}"
            }

        return self._entry("Immunization", immunization.id, resource)

    def _add_notes(self, bundle: Dict[str, Any], person: 'Person') -> None:
        """Add a DocumentReference for every encounter that has a note."""
        from synthea.world.notes import NOTE_ATTRIBUTE

        for encounter in person.record.encounters:
            text = getattr(encounter, NOTE_ATTRIBUTE, None)
            if text:
                bundle["entry"].append(
                    self.create_document_reference_entry(encounter, text, person))

    def create_document_reference_entry(self, encounter, text: str,
                                        person: 'Person') -> Dict[str, Any]:
        """The encounter's clinical note, as a DocumentReference.

        The note is carried base64-encoded in `content.attachment.data`, which
        is how a FHIR server expects an inline document; a consumer that wants
        the text decodes it rather than parsing a narrative.
        """
        from synthea.world.notes import NOTE_CODE, NOTE_DISPLAY

        encoded = base64.b64encode(text.encode('utf-8')).decode('ascii')
        written = encounter.end_time or encounter.time

        resource: Dict[str, Any] = {
            "resourceType": "DocumentReference",
            "id": _note_uuid(encounter),
            "status": "current",
            "docStatus": "final",
            "type": {"coding": [{
                "system": "http://loinc.org",
                "code": NOTE_CODE,
                "display": NOTE_DISPLAY,
            }]},
            # A US Core code system: only claimed where US Core is the profile.
            "category": [{"coding": [{
                "system": "http://hl7.org/fhir/us/core/CodeSystem/us-core-documentreference-category",
                "code": "clinical-note",
                "display": "Clinical Note",
            }]}] if self.profile.us_extensions else None,
            "subject": self._subject(person),
            "date": fhir_datetime(written),
            "content": [{
                "attachment": {
                    "contentType": "text/plain; charset=utf-8",
                    "data": encoded,
                },
                "format": {
                    "system": "http://ihe.net/fhir/ValueSet/IHE.FormatCode.codesystem",
                    "code": "urn:ihe:iti:xds:2017:mimeTypeSufficient",
                    "display": "mimeType Sufficient",
                },
            }],
            "context": {
                "encounter": [{"reference": f"urn:uuid:{encounter.id}"}],
                "period": {
                    "start": fhir_datetime(encounter.time),
                    "end": fhir_datetime(encounter.end_time),
                },
            },
        }

        clinician = getattr(encounter, 'clinician', None)
        if clinician is not None:
            resource["author"] = [{
                "reference": f"urn:uuid:{_practitioner_uuid(clinician)}"
            }]

        provider = getattr(encounter, 'provider', None)
        if provider is not None:
            resource["custodian"] = {
                "reference": f"urn:uuid:{_organization_uuid(provider)}"
            }

        return self._entry("DocumentReference", resource["id"], resource)

    def _add_care_team(self, bundle: Dict[str, Any], person: 'Person') -> None:
        """Add every facility and practitioner the record references, once.

        A bundle that references an Organization must contain it, or the
        transaction cannot be loaded.
        """
        providers: Dict[str, Any] = {}
        clinicians: Dict[str, Any] = {}

        for encounter in person.record.encounters:
            provider = getattr(encounter, 'provider', None)
            if provider is not None:
                providers.setdefault(provider.id, provider)
            clinician = getattr(encounter, 'clinician', None)
            if clinician is not None:
                clinicians.setdefault(clinician.id, clinician)
                if clinician.provider is not None:
                    providers.setdefault(clinician.provider.id, clinician.provider)

        for provider in providers.values():
            bundle["entry"].append(self.create_organization_entry(provider))
            bundle["entry"].append(self.create_location_entry(provider))

        for clinician in clinicians.values():
            bundle["entry"].append(self.create_practitioner_entry(clinician))
            bundle["entry"].append(self.create_practitioner_role_entry(clinician))

    def create_organization_entry(self, provider) -> Dict[str, Any]:
        """Create a FHIR Organization resource entry for a facility."""
        resource: Dict[str, Any] = {
            "resourceType": "Organization",
            "id": _organization_uuid(provider),
            "active": True,
            "identifier": [{
                "system": "https://github.com/synthetichealth/synthea",
                "value": provider.id,
            }],
            "name": provider.name,
            "type": [{"coding": [{
                "system": "http://terminology.hl7.org/CodeSystem/organization-type",
                "code": "prov",
                "display": "Healthcare Provider",
            }]}],
            "address": [_facility_address(provider, self.country)],
        }
        if provider.phone:
            resource["telecom"] = [{"system": "phone", "value": provider.phone}]

        return self._entry("Organization", resource["id"], resource)

    def create_location_entry(self, provider) -> Dict[str, Any]:
        """Create a FHIR Location resource entry for a facility."""
        resource: Dict[str, Any] = {
            "resourceType": "Location",
            "id": _location_uuid(provider),
            "status": "active",
            "name": provider.name,
            "address": _facility_address(provider, self.country),
            "managingOrganization": {
                "reference": f"urn:uuid:{_organization_uuid(provider)}"
            },
        }

        latitude, longitude = provider.coordinates
        if latitude or longitude:
            resource["position"] = {"latitude": latitude, "longitude": longitude}

        return self._entry("Location", resource["id"], resource)

    def create_practitioner_entry(self, clinician) -> Dict[str, Any]:
        """Create a FHIR Practitioner resource entry."""
        resource: Dict[str, Any] = {
            "resourceType": "Practitioner",
            "id": _practitioner_uuid(clinician),
            "active": True,
            "name": [{
                "use": "official",
                "family": clinician.last_name,
                "given": [clinician.first_name],
                "prefix": ["Dr."],
            }],
        }
        if clinician.identifier:
            identifier: Dict[str, Any] = {}
            if clinician.identifier_type:
                type_system, type_code, type_display = clinician.identifier_type
                identifier["type"] = {"coding": [{
                    "system": type_system,
                    "code": type_code,
                    "display": type_display,
                }]}
            identifier["system"] = (clinician.identifier_system
                                    or "http://hl7.org/fhir/sid/us-npi")
            identifier["value"] = clinician.identifier
            resource["identifier"] = [identifier]

        return self._entry("Practitioner", resource["id"], resource)

    def create_practitioner_role_entry(self, clinician) -> Dict[str, Any]:
        """Link a practitioner to the facility they work at."""
        resource: Dict[str, Any] = {
            "resourceType": "PractitionerRole",
            "id": _practitioner_role_uuid(clinician),
            "active": True,
            "practitioner": {
                "reference": f"urn:uuid:{_practitioner_uuid(clinician)}"
            },
            "specialty": [{"text": clinician.specialty}],
        }
        if clinician.provider is not None:
            resource["organization"] = {
                "reference": f"urn:uuid:{_organization_uuid(clinician.provider)}"
            }

        return self._entry("PractitionerRole", resource["id"], resource)

    def _add_financial(self, bundle: Dict[str, Any], person: 'Person') -> None:
        """Add coverage, and a claim per encounter that cost something.

        A claim is only meaningful with the payer that was in force on the day,
        which is why the cost split is computed as entries are recorded rather
        than here.
        """
        history = person.attributes.get('coverage_history') or []
        # A locale whose health system does not bill per visit (a tax-funded
        # national service) produces coverage but no claims.
        claims = getattr(self.conventions, 'produces_claims', True)
        priced = [encounter for encounter in person.record.encounters
                  if getattr(encounter, 'cost', None)] if claims else []

        # A Claim must reference a Coverage that is in the bundle, and FHIR
        # requires the reference. A patient can have priced care and no
        # coverage history at all — the insurance module never ran, or they
        # were uninsured for the whole record — and the claim then pointed at
        # a Coverage that was never emitted. Self-pay is a real answer to
        # "who covers this", so it is written down rather than left dangling.
        if priced and not history:
            history = [_self_pay(person, priced)]

        insurers: Dict[str, Any] = {}

        for index, coverage in enumerate(history):
            if coverage.plan is not None:
                insurers.setdefault(coverage.plan.payer.id, coverage.plan.payer)
            bundle["entry"].append(
                self.create_coverage_entry(coverage, index, person))

        for payer in insurers.values():
            bundle["entry"].append(self.create_payer_entry(payer))

        for encounter in priced:
            bundle["entry"].append(self.create_claim_entry(encounter, person))
            bundle["entry"].append(
                self.create_explanation_of_benefit_entry(encounter, person))

    def create_payer_entry(self, payer) -> Dict[str, Any]:
        """The insurer, as an Organization."""
        resource: Dict[str, Any] = {
            "resourceType": "Organization",
            "id": _payer_uuid(payer),
            "active": True,
            "identifier": [{
                "system": "https://github.com/synthetichealth/synthea",
                "value": payer.id,
            }],
            "name": payer.name,
            "type": [{"coding": [{
                "system": "http://terminology.hl7.org/CodeSystem/organization-type",
                "code": "ins",
                "display": "Insurance Company",
            }]}],
        }
        return self._entry("Organization", resource["id"], resource)

    def create_coverage_entry(self, coverage, index: int,
                              person: 'Person') -> Dict[str, Any]:
        """One period of insurance cover."""
        resource: Dict[str, Any] = {
            "resourceType": "Coverage",
            "id": _coverage_uuid(person, index),
            "status": "active" if coverage.end is None else "cancelled",
            "beneficiary": self._subject(person),
            "period": {
                "start": fhir_datetime(coverage.start),
                "end": fhir_datetime(coverage.end),
            },
            "type": {"coding": [{
                "system": "http://terminology.hl7.org/CodeSystem/v3-ActCode",
                "code": COVERAGE_TYPES.get(coverage.kind, 'PUBLICPOL'),
            }]},
        }

        if coverage.plan is not None:
            resource["payor"] = [{
                "reference": f"urn:uuid:{_payer_uuid(coverage.plan.payer)}",
                "display": coverage.plan.payer.name,
            }]
            resource["class"] = [{
                "type": {"coding": [{
                    "system": "http://terminology.hl7.org/CodeSystem/coverage-class",
                    "code": "plan",
                }]},
                "value": coverage.plan.id,
                "name": coverage.plan.name,
            }]
        else:
            # An uninsured period is still a fact about the patient, and FHIR
            # requires a payor, so the patient is their own.
            resource["payor"] = [self._subject(person)]

        return self._entry("Coverage", resource["id"], resource)

    def create_claim_entry(self, encounter, person: 'Person') -> Dict[str, Any]:
        """The claim submitted for an encounter."""
        resource: Dict[str, Any] = {
            "resourceType": "Claim",
            "id": _claim_uuid(encounter),
            "status": "active",
            "type": {"coding": [{
                "system": "http://terminology.hl7.org/CodeSystem/claim-type",
                "code": "institutional",
            }]},
            "use": "claim",
            "patient": self._subject(person),
            "created": fhir_datetime(encounter.time),
            "provider": (
                {"reference": f"urn:uuid:{_organization_uuid(encounter.provider)}"}
                if getattr(encounter, 'provider', None) is not None
                else self._subject(person)
            ),
            "priority": {"coding": [{
                "system": "http://terminology.hl7.org/CodeSystem/processpriority",
                "code": "normal",
            }]},
            "item": [{
                "sequence": 1,
                "productOrService": (
                    {"coding": codings(encounter.codes)} if encounter.codes
                    else {"text": "Encounter"}
                ),
                "encounter": [{"reference": f"urn:uuid:{encounter.id}"}],
                "net": _money(encounter.cost, self.currency),
            }],
            "total": _money(encounter.cost, self.currency),
        }

        coverage = getattr(encounter, 'coverage', None)
        resource["insurance"] = [{
            "sequence": 1,
            "focal": True,
            "coverage": {
                "reference": f"urn:uuid:{_coverage_uuid(person, _coverage_index(person, coverage))}"
            },
        }]
        if coverage is not None and coverage.plan is not None:
            resource["insurer"] = {
                "reference": f"urn:uuid:{_payer_uuid(coverage.plan.payer)}"
            }

        return self._entry("Claim", resource["id"], resource)

    def create_explanation_of_benefit_entry(self, encounter,
                                            person: 'Person') -> Dict[str, Any]:
        """How the claim was adjudicated between payer and patient."""
        coverage = getattr(encounter, 'coverage', None)

        resource: Dict[str, Any] = {
            "resourceType": "ExplanationOfBenefit",
            "id": _eob_uuid(encounter),
            "status": "active",
            "type": {"coding": [{
                "system": "http://terminology.hl7.org/CodeSystem/claim-type",
                "code": "institutional",
            }]},
            "use": "claim",
            "patient": self._subject(person),
            "created": fhir_datetime(encounter.time),
            "outcome": "complete",
            "insurer": (
                {"reference": f"urn:uuid:{_payer_uuid(coverage.plan.payer)}"}
                if coverage is not None and coverage.plan is not None
                else self._subject(person)
            ),
            "provider": (
                {"reference": f"urn:uuid:{_organization_uuid(encounter.provider)}"}
                if getattr(encounter, 'provider', None) is not None
                else self._subject(person)
            ),
            "claim": {"reference": f"urn:uuid:{_claim_uuid(encounter)}"},
            "insurance": [{
                "focal": True,
                "coverage": {
                    "reference": f"urn:uuid:{_coverage_uuid(person, _coverage_index(person, coverage))}"
                },
            }],
            "item": [{
                "sequence": 1,
                "productOrService": (
                    {"coding": codings(encounter.codes)} if encounter.codes
                    else {"text": "Encounter"}
                ),
                "adjudication": [
                    _adjudication('submitted', encounter.cost, self.currency),
                    _adjudication('benefit', encounter.payer_cost or 0.0, self.currency),
                    _adjudication('copay', encounter.patient_cost or 0.0, self.currency),
                ],
            }],
            "total": [{
                "category": {"coding": [{
                    "system": "http://terminology.hl7.org/CodeSystem/adjudication",
                    "code": "submitted",
                }]},
                "amount": _money(encounter.cost, self.currency),
            }],
        }

        return self._entry("ExplanationOfBenefit", resource["id"], resource)
    def create_allergy_intolerance_entry(self, allergy,
                                         person: 'Person') -> Dict[str, Any]:
        """The patient's allergy, with whatever reaction the module recorded."""
        resource: Dict[str, Any] = {
            "resourceType": "AllergyIntolerance",
            "id": allergy.id,
            "clinicalStatus": {"coding": [{
                "system": "http://terminology.hl7.org/CodeSystem/allergyintolerance-clinical",
                "code": "resolved" if allergy.end_time else "active",
            }]},
            "verificationStatus": {"coding": [{
                "system": "http://terminology.hl7.org/CodeSystem/allergyintolerance-verification",
                "code": "confirmed",
            }]},
            "type": "allergy",
            "category": [_allergy_category(allergy)],
            "code": {"coding": codings(allergy.codes)} if allergy.codes else None,
            "patient": self._subject(person),
            "recordedDate": fhir_datetime(allergy.time),
            "onsetDateTime": fhir_datetime(allergy.time),
        }

        if allergy.severity:
            resource["criticality"] = _allergy_criticality(allergy.severity)

        if allergy.reactions:
            manifestations = [
                {"coding": [coding(reaction)]} if not isinstance(reaction, str)
                else {"text": reaction}
                for reaction in allergy.reactions
            ]
            reaction: Dict[str, Any] = {"manifestation": manifestations}
            if allergy.severity in ('mild', 'moderate', 'severe'):
                reaction["severity"] = allergy.severity
            resource["reaction"] = [reaction]

        if allergy.encounter is not None:
            resource["encounter"] = {
                "reference": f"urn:uuid:{allergy.encounter.id}"}

        return self._entry("AllergyIntolerance", allergy.id, resource)

    def create_goal_entry(self, careplan, index: int, goal,
                          person: 'Person') -> Dict[str, Any]:
        """One goal of a care plan.

        The record holds goals as free text, which is what the modules write,
        so the description is a `text` rather than an invented code.
        """
        resource: Dict[str, Any] = {
            "resourceType": "Goal",
            "id": _goal_uuid(careplan, index),
            "lifecycleStatus": "completed" if careplan.end_time else "active",
            "description": (
                {"coding": [coding(goal)]} if hasattr(goal, 'code')
                else {"text": str(goal)}
            ),
            "subject": self._subject(person),
            "startDate": careplan.time.date().isoformat(),
        }
        return self._entry("Goal", resource["id"], resource)

    def create_care_team_entry(self, careplan,
                               person: 'Person') -> Dict[str, Any]:
        """Who is looking after the patient for this care plan."""
        resource: Dict[str, Any] = {
            "resourceType": "CareTeam",
            "id": _care_team_uuid(careplan),
            "status": "inactive" if careplan.end_time else "active",
            "subject": self._subject(person),
            "period": {
                "start": fhir_datetime(careplan.time),
                "end": fhir_datetime(careplan.end_time),
            },
        }

        encounter = careplan.encounter
        clinician = getattr(encounter, 'clinician', None) if encounter else None
        provider = getattr(encounter, 'provider', None) if encounter else None

        participants: List[Dict[str, Any]] = [{
            "role": [{"coding": [{
                "system": "http://snomed.info/sct",
                "code": "116154003",
                "display": "Patient",
            }]}],
            "member": self._subject(person),
        }]

        if clinician is not None:
            participants.append({
                "role": [{"coding": [{
                    "system": "http://snomed.info/sct",
                    "code": "223366009",
                    "display": "Healthcare professional",
                }]}],
                "member": {
                    "reference": f"urn:uuid:{_practitioner_uuid(clinician)}"},
            })

        if provider is not None:
            resource["managingOrganization"] = [
                {"reference": f"urn:uuid:{_organization_uuid(provider)}"}]

        resource["participant"] = participants

        if encounter is not None:
            resource["encounter"] = {"reference": f"urn:uuid:{encounter.id}"}

        return self._entry("CareTeam", resource["id"], resource)

    def create_care_plan_entry(self, careplan,
                               person: 'Person') -> Dict[str, Any]:
        """The care plan, pointing at the goals and team created alongside it."""
        resource: Dict[str, Any] = {
            "resourceType": "CarePlan",
            "id": careplan.id,
            "status": "completed" if careplan.end_time else "active",
            "intent": "plan",
            "category": [{"coding": [{
                "system": "http://hl7.org/fhir/us/core/CodeSystem/careplan-category",
                "code": "assess-plan",
            }]}],
            "subject": self._subject(person),
            "period": {
                "start": fhir_datetime(careplan.time),
                "end": fhir_datetime(careplan.end_time),
            },
            "careTeam": [
                {"reference": f"urn:uuid:{_care_team_uuid(careplan)}"}],
        }

        if careplan.codes:
            resource["category"].append({"coding": codings(careplan.codes)})

        if careplan.goals:
            resource["goal"] = [
                {"reference": f"urn:uuid:{_goal_uuid(careplan, index)}"}
                for index in range(len(careplan.goals))
            ]

        if careplan.activities:
            resource["activity"] = [
                {"detail": {
                    "status": "completed" if careplan.end_time else "in-progress",
                    "code": ({"coding": [coding(activity)]}
                             if hasattr(activity, 'code')
                             else {"text": str(activity)}),
                }}
                for activity in careplan.activities
            ]

        if careplan.encounter is not None:
            resource["encounter"] = {
                "reference": f"urn:uuid:{careplan.encounter.id}"}

        return self._entry("CarePlan", careplan.id, resource)

    def create_diagnostic_report_entry(self, report,
                                       person: 'Person') -> Dict[str, Any]:
        """A panel of results, referencing the Observations it is made of."""
        resource: Dict[str, Any] = {
            "resourceType": "DiagnosticReport",
            "id": report.id,
            "status": "final",
            "category": [{"coding": [{
                "system": "http://terminology.hl7.org/CodeSystem/v2-0074",
                "code": "LAB",
            }]}],
            "code": {"coding": codings(report.codes)} if report.codes else None,
            "subject": self._subject(person),
            "effectiveDateTime": fhir_datetime(report.time),
            "issued": fhir_datetime(report.time),
        }

        if report.observations:
            resource["result"] = [
                {"reference": f"urn:uuid:{observation.id}"}
                for observation in report.observations
            ]

        if report.encounter is not None:
            resource["encounter"] = {
                "reference": f"urn:uuid:{report.encounter.id}"}

        provider = (getattr(report.encounter, 'provider', None)
                    if report.encounter else None)
        if provider is not None:
            resource["performer"] = [
                {"reference": f"urn:uuid:{_organization_uuid(provider)}"}]

        return self._entry("DiagnosticReport", report.id, resource)

    def create_device_entry(self, device, person: 'Person') -> Dict[str, Any]:
        """An implanted or issued device, with a UDI carrier.

        The UDI is derived from the device's own id so it is stable across a
        run, and it is not a registered issuing agency's number: these are
        synthetic devices and must not collide with a real UDI.
        """
        resource: Dict[str, Any] = {
            "resourceType": "Device",
            "id": device.id,
            "status": "inactive" if device.end_time else "active",
            "patient": self._subject(person),
            "manufactureDate": fhir_datetime(device.time),
            "type": {"coding": codings(device.codes)} if device.codes else None,
            "udiCarrier": [{
                "deviceIdentifier": _device_identifier(device),
                "carrierHRF": _device_udi(device),
            }],
        }

        if device.manufacturer:
            resource["manufacturer"] = device.manufacturer
        if device.model:
            resource["modelNumber"] = device.model
        if device.end_time:
            resource["expirationDate"] = fhir_datetime(device.end_time)

        return self._entry("Device", device.id, resource)

    def create_supply_delivery_entry(self, supply,
                                     person: 'Person') -> Dict[str, Any]:
        """Supplies handed to the patient."""
        resource: Dict[str, Any] = {
            "resourceType": "SupplyDelivery",
            "id": supply.id,
            "status": "completed",
            "patient": self._subject(person),
            "type": {"coding": [{
                "system": "http://terminology.hl7.org/CodeSystem/supply-item-type",
                "code": "device",
            }]},
            "suppliedItem": {
                "quantity": {"value": supply.quantity},
                "itemCodeableConcept": (
                    {"coding": codings(supply.codes)} if supply.codes else None),
            },
            "occurrenceDateTime": fhir_datetime(supply.time),
        }

        provider = (getattr(supply.encounter, 'provider', None)
                    if supply.encounter else None)
        if provider is not None:
            resource["supplier"] = {
                "reference": f"urn:uuid:{_organization_uuid(provider)}"}

        return self._entry("SupplyDelivery", supply.id, resource)

    def create_provenance_entry(self, bundle: Dict[str, Any],
                                person: 'Person') -> Dict[str, Any]:
        """Says this record was generated, and by what.

        A consumer that mixes synthetic and real data needs to be able to tell
        them apart from the record itself rather than from where the file came
        from. The Provenance targets every other entry in the bundle.
        """
        targets = [
            {"reference": entry["fullUrl"]}
            for entry in bundle["entry"]
            if entry.get("fullUrl")
        ]

        resource: Dict[str, Any] = {
            "resourceType": "Provenance",
            "id": _provenance_uuid(person),
            "target": targets,
            "recorded": fhir_datetime(_record_end(person)),
            "activity": {"coding": [{
                "system": "http://terminology.hl7.org/CodeSystem/v3-DataOperation",
                "code": "CREATE",
                "display": "create",
            }]},
            "agent": [{
                "type": {"coding": [{
                    "system": "http://terminology.hl7.org/CodeSystem/provenance-participant-type",
                    "code": "assembler",
                }]},
                "who": {"display": f"PySynthea {_version()}"},
            }],
        }

        return self._entry("Provenance", resource["id"], resource)

    def _bundle_type(self) -> str:
        """The bundle type for the selected profile.

        A document profile overrides the configured transaction/collection
        choice, because a Composition-led bundle that claims to be a
        transaction is not a document and will not be read as one.
        """
        if self.profile.bundle_type:
            return self.profile.bundle_type
        return "transaction" if self.use_transaction_bundle else "collection"

    def create_composition_entry(self, bundle: Dict[str, Any],
                                 person: 'Person',
                                 sections=None) -> Dict[str, Any]:
        """The Composition that makes a bundle a document.

        Sections are built from what the bundle already contains, so a section
        never references a resource that is not there.

        The sections a profile marks as required are emitted even when empty,
        with an explicit "none known" entry. That is not padding: in a patient
        summary "no known allergies" is a clinical statement, and an absent
        allergies section means "we did not look", which is a different and
        more dangerous thing to tell a clinician.
        """
        by_type: Dict[str, List[str]] = {}
        for entry in bundle["entry"]:
            resource = entry.get("resource", {})
            by_type.setdefault(resource.get("resourceType"), []).append(
                entry["fullUrl"])

        wanted = (self.profile.composition_sections if sections is None
                  else sections)
        required = {title for title, _, _ in _required_sections(self.profile)}

        built: List[Dict[str, Any]] = []
        for title, code, types in wanted:
            references = [
                {"reference": url}
                for resource_type in types
                for url in by_type.get(resource_type, [])
            ]

            if not references and title not in required:
                continue

            section: Dict[str, Any] = {
                "title": title,
                "code": {"coding": [{
                    "system": "http://loinc.org",
                    "code": code,
                    "display": title,
                }]},
            }

            if references:
                section["entry"] = references
            else:
                section["emptyReason"] = {"coding": [{
                    "system": "http://terminology.hl7.org/CodeSystem/list-empty-reason",
                    "code": "nilknown",
                    "display": "Nil Known",
                }]}
                section["text"] = {
                    "status": "generated",
                    "div": (f'<div xmlns="http://www.w3.org/1999/xhtml">'
                            f'No known {title.lower()}.</div>'),
                }

            built.append(section)

        authored = _record_end(person)

        resource: Dict[str, Any] = {
            "resourceType": "Composition",
            "id": _composition_uuid(person),
            "status": "final",
            "type": {"coding": [{
                "system": "http://loinc.org",
                "code": "60591-5",
                "display": "Patient summary Document",
            }]},
            "subject": self._subject(person),
            "date": fhir_datetime(authored),
            "title": f"Patient Summary ({self.profile.name})",
            "section": built,
        }

        author = self._composition_author(person)
        if author is not None:
            resource["author"] = [author]

        return self._entry("Composition", resource["id"], resource)

    def _composition_author(self, person: 'Person') -> Optional[Dict[str, Any]]:
        """Who authored the summary.

        The most recent encounter's organization, because a summary is
        attributed to the institution that holds the record rather than to
        whichever clinician happened to be last.
        """
        for encounter in reversed(person.record.encounters):
            provider = getattr(encounter, 'provider', None)
            if provider is not None:
                return {"reference": f"urn:uuid:{_organization_uuid(provider)}"}
        return None

    def _map_race_code(self, race: str) -> str:
        """Map race to OMB category code."""
        race_map = {
            'white': '2106-3',
            'black': '2054-5',
            'asian': '2028-9',
            'native': '1002-5',
            'other': '2131-1'
        }
        return race_map.get(race.lower(), '2131-1')
