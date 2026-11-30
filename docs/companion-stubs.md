# ECG and DICOM companion stubs

Issue [#50](https://github.com/TIET-AI/tietai-synthea/issues/50) adds optional
files for existing ECG procedures and imaging studies. These let waveform and
imaging readers exercise file ingestion and patient/encounter linkage.

```bash
pip install 'tietai-synthea[companions]'
synthea -p 20 -s 42 -a 60-80 -r 20200101 \
  -c examples/companion-stubs.properties -o output
```

The equivalent properties are:

```properties
exporter.companions.ecg = true
exporter.companions.dicom = true
exporter.companions.ecg.duration_seconds = 10
exporter.companions.ecg.sample_rate = 500
```

Both exporters default to `false` and can be enabled separately. Enabling one
requires its optional dependency (`wfdb` or `pydicom`); missing dependencies
produce an installation message before generation. The extra supports Python
3.9 using pydicom 2.4, and newer Python versions using pydicom 3.

For library use, run `Generator` or the `Exporter` orchestrator to write both
the files and their references. `FHIRExporter.create_bundle` constructs bundle
metadata only; it does not materialize companion files.

Enabling companions does not create extra clinical procedures. A population
without ECG procedures has no ECG files; a population without imaging has no
DICOM files. `exporter.only_living` applies to companion files too.

## Files and links

```text
output/
  companions/<patient-uuid>/
    manifest.json
    ecg/ecg_<procedure-uuid-without-hyphens>.hea
    ecg/ecg_<procedure-uuid-without-hyphens>.dat
    dicom/<sop-instance-uid>.dcm
```

The per-patient manifest indexes the files and their source procedure/study.
ECG entries include lead names, sample count, rate, rhythm and the source of the
heart-rate input. It is an attachment index, not a complete regeneration manifest.

FHIR `DocumentReference` resources link each artifact to its Patient, source
Procedure or ImagingStudy, and Encounter when one exists. WFDB documents carry
both the header and data attachment. Procedure and ImagingStudy resources also
point to these documents through the `companion` extension:

`https://github.com/TIET-AI/tietai-synthea/StructureDefinition/companion`

The extension's `valueReference` names a DocumentReference in the same bundle.
That direction keeps the files linked when IPS/EHDS category bundles are built.
Bulk FHIR converts these local URNs to portable resource references as usual.
Companion documents carry a `synthetic-stub` tag and do not claim a clinical-note
US Core or IPS profile.

**Attachment URLs are relative to the run output root**, not the directory
containing a particular FHIR bundle. Keep the output directory together when
moving a dataset. For a hosted dataset, set the root URL explicitly:

```properties
exporter.companions.base_url = https://files.example.org/datasets/run-42/
```

This produces URLs such as
`https://files.example.org/datasets/run-42/companions/<patient>/dicom/<uid>.dcm`.
Serve or upload the files at that location yourself; the exporter does not host
or upload attachments. FHIR server push with companions requires this HTTP(S)
base URL. Query strings, fragments and embedded credentials are rejected.

Files are generated in private staging before their FHIR references are
published. Errors are fatal to the run. Staging is cleaned on success or failure,
and the per-patient index is published after its files. As with the existing
exporters, use separate output directories for independently running generators;
this is not a transaction across every output file in a population.

## ECG

SNOMED CT procedures `29303009` (electrocardiographic procedure) and `268400002`
(12-lead electrocardiogram), used by the bundled modules, each produce one WFDB
record. The 12 channels are I, II, III, aVR, aVL, aVF and V1–V6, in mV. The default
is 10 seconds at 500 Hz, stored as signed 16-bit samples at 1000 units/mV.
Duration accepts 0.5–60 seconds and sample rate accepts integers from 100–2000 Hz.
The sample count is the rounded product of duration and sample rate.

The latest usable heart-rate observation (LOINC `8867-4`) or patient vital at or
before the procedure supplies the rate. Measurements after the procedure are
excluded. If none is available in the supported range of 20–300 bpm, the stub uses
72 bpm and labels that fallback in the index and WFDB comments. Active SNOMED CT
`49436004` at procedure time produces irregular beat intervals and a template
without the normal P wave; resolved or future conditions do not affect it.

The signal is a deterministic parametric template using an independent seed.
It does not consume the patient's simulation random stream. The amplitudes and
morphology are placeholders, not an electrophysiology model or diagnostic test.

Read a record with [WFDB](https://wfdb.readthedocs.io/en/stable/io.html):

```python
import wfdb

record = wfdb.rdrecord("output/companions/<patient>/ecg/ecg_<procedure>")
assert record.n_sig == 12
print(record.sig_len / record.fs, record.units)
```

## DICOM

Every recorded imaging instance produces a DICOM Part 10 Secondary Capture file
with a 64×64 monochrome checkerboard. Patient identity, study time, modality,
Study/Series/SOP Instance UIDs and instance ordering come from the record.
Patient names are encoded in UTF-8. The pixel data and metadata explicitly
describe a synthetic placeholder.

When DICOM companions are enabled, the exported ImagingStudy instances declare
the Secondary Capture SOP Class (`1.2.840.10008.5.1.4.1.1.7`) to match the actual
files. Their Study, Series and SOP Instance UIDs remain the recorded identifiers.
The original record is not mutated. These are not CT/MR diagnostic images or a
DICOMweb service. Malformed or duplicate SOP Instance UIDs fail export.

Read the file with [pydicom](https://pydicom.github.io/pydicom/stable/auto_examples/input_output/plot_read_dicom.html):

```python
import pydicom

image = pydicom.dcmread("output/companions/<patient>/dicom/<uid>.dcm")
assert image.pixel_array.shape == (64, 64)
print(image.StudyInstanceUID, image.SeriesInstanceUID, image.SOPInstanceUID)
```

## Verification

`tests/test_companions.py` reads the written files with pydicom/WFDB, checks their
FHIR identifiers, all 12 leads and requested duration, checks the historical
heart-rate/AF inputs, and verifies failure cleanup and optional dependencies.
A test-only module patch forces procedures through the actual generator to
compare complete CLI output from one worker and two workers byte for byte.
This fixture tests export mechanics, not clinical plausibility. CI installs the
optional extra so these reader tests run across the supported Python/OS matrix.
