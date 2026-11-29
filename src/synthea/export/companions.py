"""Deterministic, optional ECG and DICOM companion stubs (issue #50).

Attachment URLs are relative to the output root, or to an explicitly configured
HTTP(S) base URL. File generation never consumes the patient's random stream.
"""

import hashlib
import importlib
import json
import math
import os
import random
import re
import tempfile
import uuid
from datetime import timezone
from pathlib import Path
from urllib.parse import urlsplit

SC_UID = "1.2.840.10008.5.1.4.1.1.7"
LEADS = ["I", "II", "III", "aVR", "aVL", "aVF", "V1", "V2", "V3", "V4", "V5", "V6"]
SNOMED = {"SNOMED-CT", "http://snomed.info/sct"}
LINK_EXTENSION = "https://github.com/TIET-AI/tietai-synthea/StructureDefinition/companion"


class CompanionExportError(RuntimeError):
    """Companion generation failed; references must not be published."""


def is_ecg(procedure):
    return any(
        c.system in SNOMED and str(c.code) in {"29303009", "268400002"} for c in procedure.codes
    )


def document_id(person, kind, source_id):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"synthea:{person.uuid}:{kind}:{source_id}"))


def link(person, kind, source_id):
    return {
        "url": LINK_EXTENSION,
        "valueReference": {"reference": "urn:uuid:" + document_id(person, kind, source_id)},
    }


def _instant(value):
    return (
        value.replace(tzinfo=timezone.utc)
        if value.tzinfo is None
        else value.astimezone(timezone.utc)
    )


def ecg_context(person, procedure):
    """Use only measurements and conditions available at the procedure time."""
    when = _instant(procedure.time)
    candidates = []
    for observation in person.record.observations:
        if (
            _instant(observation.time) <= when
            and observation.unit in {"/min", "bpm", "beats/min"}
            and any(
                c.system in {"LOINC", "http://loinc.org"} and str(c.code) == "8867-4"
                for c in observation.codes
            )
        ):
            candidates.append((observation.time, observation.value, "recorded-heart-rate"))
    vital = person.vital_signs.get("Heart Rate", {})
    if (
        vital.get("time") is not None
        and _instant(vital["time"]) <= when
        and vital.get("unit") in {"/min", "bpm", "beats/min"}
    ):
        candidates.append((vital["time"], vital.get("value"), "patient-vital"))
    rate, source = 72.0, "fallback-72-bpm"
    for _, value, candidate_source in sorted(
        candidates, key=lambda x: _instant(x[0]), reverse=True
    ):
        if (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(value)
            and 20 <= value <= 300
        ):
            rate, source = float(value), candidate_source
            break
    af = any(
        _instant(c.time) <= when
        and (c.end_time is None or when < _instant(c.end_time))
        and any(code.system in SNOMED and str(code.code) == "49436004" for code in c.codes)
        for c in person.record.conditions
    )
    return {
        "heart_rate_bpm": rate,
        "heart_rate_source": source,
        "rhythm": "atrial-fibrillation-stub" if af else "sinus-stub",
    }


class Settings:
    def __init__(self, config):
        self.ecg = config.get_bool("exporter.companions.ecg", False)
        self.dicom = config.get_bool("exporter.companions.dicom", False)
        self.duration, self.fs = 10.0, 500
        if self.ecg:
            try:
                self.duration = float(config.get("exporter.companions.ecg.duration_seconds", 10))
                rate = float(config.get("exporter.companions.ecg.sample_rate", 500))
                if not math.isfinite(self.duration) or not 0.5 <= self.duration <= 60:
                    raise ValueError()
                if not math.isfinite(rate) or not rate.is_integer() or not 100 <= rate <= 2000:
                    raise ValueError()
                self.fs = int(rate)
            except (TypeError, ValueError, OverflowError) as error:
                raise ValueError(
                    "Companion ECG requires duration_seconds in [0.5, 60] and integer sample_rate in [100, 2000]"
                ) from error
        self.base_url = str(config.get("exporter.companions.base_url", "") or "").strip()
        if self.base_url:
            url = urlsplit(self.base_url)
            if (
                url.scheme not in {"http", "https"}
                or not url.netloc
                or url.query
                or url.fragment
                or url.username
                or url.password
            ):
                raise ValueError(
                    "exporter.companions.base_url must be an HTTP(S) directory URL without credentials, query or fragment"
                )
        if config.get("exporter.fhir.server_url") and not self.base_url:
            raise ValueError(
                "FHIR server push with companions requires exporter.companions.base_url pointing to the hosted output directory"
            )

    def url(self, path):
        return self.base_url.rstrip("/") + "/" + path if self.base_url else path


def dicom_instances(person):
    seen = set()
    for study in person.record.imaging_studies:
        for series_number, series in enumerate(study.series, 1):
            for instance_number, instance in enumerate(series.get("instances", []), 1):
                uid = instance.get("uid")
                if uid in seen:
                    raise CompanionExportError("Duplicate companion SOP Instance UID: " + str(uid))
                seen.add(uid)
                yield study, series, instance, series_number, instance_number


def _relative(person, filename):
    # UUID parsing also prevents custom input from escaping the output directory.
    patient_id = str(uuid.UUID(str(person.uuid)))
    return f"companions/{patient_id}/{filename}"


def ecg_name(procedure):
    return "ecg_" + uuid.UUID(str(procedure.id)).hex


def waveform(person, procedure, context, settings):
    """Parametric PQRST signals; a test stub, not an electrophysiology model."""
    import numpy as np

    seed = hashlib.sha256(f"{person.seed}/{person.uuid}/{procedure.id}/ecg-v1".encode()).digest()
    rng = random.Random(int.from_bytes(seed, "big"))
    t = np.arange(round(settings.duration * settings.fs), dtype=float) / settings.fs
    af = context["rhythm"] == "atrial-fibrillation-stub"
    wave = np.zeros_like(t)
    rr = 60.0 / context["heart_rate_bpm"]
    beat = -rr
    while beat < settings.duration + rr:
        phases = [(-0.035, 0.012, -0.12), (0, 0.012, 1.0), (0.025, 0.015, -0.25), (0.28, 0.07, 0.3)]
        if not af:
            phases.append((-0.18, 0.035, 0.12))
        for offset, width, amplitude in phases:
            wave += amplitude * np.exp(-0.5 * ((t - beat - offset) / width) ** 2)
        beat += rr * (rng.uniform(0.55, 1.45) if af else 1.0)
    drift = 0.015 * np.sin(2 * np.pi * 0.3 * t + rng.random() * 2 * np.pi)
    if af:
        drift += 0.04 * np.sin(2 * np.pi * 6.0 * t)
    lead_i, lead_ii = 0.8 * wave + drift, wave + 0.7 * drift
    return np.column_stack(
        [
            lead_i,
            lead_ii,
            lead_ii - lead_i,
            -(lead_i + lead_ii) / 2,
            lead_i - lead_ii / 2,
            lead_ii - lead_i / 2,
            *[scale * wave + drift for scale in (-0.5, 0.2, 0.7, 1.1, 1.0, 0.8)],
        ]
    )


class CompanionExporter:
    def __init__(self, config, base_dir):
        self.settings, self.base_dir = Settings(config), Path(base_dir)
        for enabled, dependency in ((self.settings.ecg, "wfdb"), (self.settings.dicom, "pydicom")):
            if enabled:
                try:
                    importlib.import_module(dependency)
                except ImportError as error:
                    raise ImportError(
                        f"Companion export needs {dependency}; install 'tietai-synthea[companions]'"
                    ) from error

    def export(self, person):
        if not getattr(person, "record", None):
            return
        artifacts = []
        try:
            (self.base_dir / _relative(person, "manifest.json")).unlink(missing_ok=True)
            with tempfile.TemporaryDirectory(
                prefix=".synthea-companions-", dir=self.base_dir
            ) as temp:
                stage = Path(temp)
                if self.settings.ecg:
                    for procedure in person.record.procedures:
                        if is_ecg(procedure):
                            artifacts.append(self._ecg(stage, person, procedure))
                if self.settings.dicom:
                    for item in dicom_instances(person):
                        artifacts.append(self._dicom(stage, person, *item))
                if not artifacts:
                    return
                manifest = {
                    "schema_version": 1,
                    "patient_id": person.uuid,
                    "description": "Synthetic companion stubs, not diagnostic recordings or images",
                    "artifacts": artifacts,
                }
                manifest_path = stage / _relative(person, "manifest.json")
                manifest_path.parent.mkdir(parents=True, exist_ok=True)
                manifest_path.write_text(
                    json.dumps(manifest, sort_keys=True, indent=2) + "\n", encoding="utf-8"
                )
                # Only publish after every file for the patient was generated.
                for source in sorted(stage.rglob("*")):
                    if source.is_file() and source != manifest_path:
                        target = self.base_dir / source.relative_to(stage)
                        target.parent.mkdir(parents=True, exist_ok=True)
                        os.replace(source, target)
                target = self.base_dir / manifest_path.relative_to(stage)
                os.replace(manifest_path, target)
        except Exception as error:
            raise CompanionExportError(
                f"Companion export failed for patient {person.uuid}: {error}"
            ) from error

    def _ecg(self, stage, person, procedure):
        import wfdb

        context = ecg_context(person, procedure)
        name = ecg_name(procedure)
        path = stage / _relative(person, f"ecg/{name}")
        path.parent.mkdir(parents=True, exist_ok=True)
        when = _instant(procedure.time).replace(tzinfo=None)
        wfdb.wrsamp(
            name,
            fs=self.settings.fs,
            units=["mV"] * 12,
            sig_name=LEADS,
            p_signal=waveform(person, procedure, context, self.settings),
            fmt=["16"] * 12,
            adc_gain=[1000] * 12,
            baseline=[0] * 12,
            base_date=when.date(),
            base_time=when.time(),
            write_dir=str(path.parent),
            comments=[
                "SYNTHETIC PARAMETRIC STUB - NOT DIAGNOSTIC",
                "patient=" + str(person.uuid),
                "procedure=" + str(procedure.id),
                json.dumps(context, sort_keys=True),
            ],
        )
        return {
            "kind": "ecg",
            "procedure_id": procedure.id,
            **context,
            "sample_rate_hz": self.settings.fs,
            "samples": round(self.settings.duration * self.settings.fs),
            "leads": LEADS,
            "files": [_relative(person, f"ecg/{name}{ext}") for ext in (".hea", ".dat")],
        }

    def _dicom(self, stage, person, study, series, instance, series_number, instance_number):
        import numpy as np
        import pydicom
        from pydicom.dataset import FileDataset, FileMetaDataset
        from pydicom.uid import UID, ExplicitVRLittleEndian

        uids = (study.dicom_uid, series.get("uid"), instance.get("uid"))
        if any(
            not isinstance(value, str)
            or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)+", value)
            or not UID(value).is_valid
            for value in uids
        ):
            raise ValueError("Companion DICOM needs valid Study, Series and SOP Instance UIDs")
        relative = _relative(person, f"dicom/{uids[2]}.dcm")
        path = stage / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        meta = FileMetaDataset()
        meta.MediaStorageSOPClassUID = SC_UID
        meta.MediaStorageSOPInstanceUID = uids[2]
        meta.TransferSyntaxUID = ExplicitVRLittleEndian
        meta.ImplementationClassUID = "2.25." + str(
            uuid.uuid5(uuid.NAMESPACE_URL, "synthea:companions:v1").int
        )
        meta.ImplementationVersionName = "SYNTHCOMPANION1"
        ds = FileDataset(str(path), {}, file_meta=meta, preamble=b"\0" * 128)
        ds.SpecificCharacterSet = "ISO_IR 192"
        ds.SOPClassUID, ds.SOPInstanceUID = SC_UID, uids[2]
        ds.StudyInstanceUID, ds.SeriesInstanceUID = uids[:2]
        ds.PatientID = str(person.uuid)
        ds.PatientName = (
            f"{person.attributes.get('last_name', '')}^{person.attributes.get('first_name', '')}"
        )
        ds.PatientBirthDate = person.birth_date.strftime("%Y%m%d") if person.birth_date else ""
        ds.PatientSex = person.gender if person.gender in {"M", "F"} else "O"
        when = _instant(study.time)
        ds.StudyDate = ds.SeriesDate = ds.ContentDate = when.strftime("%Y%m%d")
        ds.StudyTime = ds.SeriesTime = ds.ContentTime = when.strftime("%H%M%S")
        ds.TimezoneOffsetFromUTC = "+0000"
        ds.StudyID, ds.AccessionNumber, ds.ReferringPhysicianName = (
            str(study.id).replace("-", "")[:16],
            "",
            "",
        )
        ds.SeriesNumber, ds.InstanceNumber = series_number, instance_number
        modality = series.get("modality")
        ds.Modality = (
            modality.get("code") if isinstance(modality, dict) else getattr(modality, "code", None)
        ) or "OT"
        ds.SeriesDescription = "Synthetic Secondary Capture placeholder"
        ds.Manufacturer, ds.ConversionType = "TietAI", "WSD"
        ds.ImageType = ["DERIVED", "SECONDARY"]
        ds.PatientOrientation = ""
        ds.ImageComments = "SYNTHETIC PLACEHOLDER - NOT DIAGNOSTIC"
        ds.BurnedInAnnotation = "NO"
        ds.Rows = ds.Columns = 64
        ds.SamplesPerPixel = 1
        ds.PhotometricInterpretation = "MONOCHROME2"
        ds.BitsAllocated = ds.BitsStored = 8
        ds.HighBit, ds.PixelRepresentation = 7, 0
        y, x = np.indices((64, 64))
        ds.PixelData = (32 + 160 * ((x // 8 + y // 8) % 2)).astype("uint8").tobytes()
        if int(pydicom.__version__.split(".")[0]) >= 3:
            ds.save_as(path, enforce_file_format=True)
        else:  # Python 3.9 uses pydicom 2.4.
            ds.is_little_endian, ds.is_implicit_VR = True, False
            ds.save_as(path, write_like_original=False)
        return {
            "kind": "dicom",
            "imaging_study_id": study.id,
            "study_uid": uids[0],
            "series_uid": uids[1],
            "sop_instance_uid": uids[2],
            "sop_class_uid": SC_UID,
            "files": [relative],
        }


def fhir_entries(exporter, person):
    """Build references without writing files or importing optional libraries."""
    from synthea.export.fhir import fhir_datetime

    settings = Settings(exporter.config)
    documents = []
    if settings.ecg:
        for procedure in person.record.procedures:
            if is_ecg(procedure):
                name = ecg_name(procedure)
                files = [
                    (f"ecg/{name}.hea", "text/plain"),
                    (f"ecg/{name}.dat", "application/octet-stream"),
                ]
                documents.append(("ecg", procedure.id, procedure, "Procedure", files))
    if settings.dicom:
        for study, _, instance, _, _ in dicom_instances(person):
            documents.append(
                (
                    "dicom",
                    instance["uid"],
                    study,
                    "ImagingStudy",
                    [(f"dicom/{instance['uid']}.dcm", "application/dicom")],
                )
            )
    entries = []
    for kind, source_id, source, source_type, files in documents:
        resource = {
            "resourceType": "DocumentReference",
            "id": document_id(person, kind, source_id),
            "status": "current",
            "docStatus": "final",
            "type": {
                "coding": [{"system": "urn:tietai:synthea:companion", "code": kind + "-stub"}]
            },
            "subject": {"reference": "urn:uuid:" + str(person.uuid)},
            "date": fhir_datetime(source.time),
            "description": "Synthetic " + kind.upper() + " companion stub; not diagnostic",
            "content": [
                {
                    "attachment": {
                        "contentType": mime,
                        "url": settings.url(_relative(person, path)),
                        "title": "Synthetic " + kind.upper() + " stub",
                    }
                }
                for path, mime in files
            ],
            "context": {"related": [{"reference": "urn:uuid:" + str(source.id)}]},
        }
        if source.encounter:
            resource["context"]["encounter"] = [
                {"reference": "urn:uuid:" + str(source.encounter.id)}
            ]
        entry = exporter._entry("DocumentReference", resource["id"], resource)
        # Binary test stubs do not claim the clinical-note US Core/IPS profiles.
        entry["resource"]["meta"] = {
            "tag": [{"system": "urn:tietai:synthea:companion", "code": "synthetic-stub"}]
        }
        entries.append(entry)
    return entries
