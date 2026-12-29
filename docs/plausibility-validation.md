# Clinical plausibility validation

`synthea validate` reads exported synthetic records without changing them or
contacting a FHIR server. It checks chronology, reference integrity, documented
medication indications, and a small curated table of clinical review rules.
Passing means no hard violation of the loaded rules was found. It is not clinical
certification, full FHIR profile validation, or evidence of population calibration.

```sh
synthea -p 100 -s 49 -r 20200101 -a 0-100 -o output
synthea validate output --require-patients 100 --report plausibility-report.json
```

The command exits **1** for hard violations and **0** for a pass, including a pass
with warnings. `--fail-on-warning` also exits 1 for warnings. Invalid command
arguments exit 2. With no `--report`, the JSON report goes to standard output.
Report files must be outside the input directory, preserving the dataset and its
manifest checksums. Reports do not rewrite or repair input records.

## Inputs and reference scope

- A run directory selects `fhir/`, keeping dirty-data collections and archived
  inputs outside the clean validation scope. To validate intentionally dirty
  data, pass its directory explicitly; its label produces a warning.
- Bundle files are discovered recursively, including Spanish document bundles.
  Each bundle is a self-contained reference context. Matching `fullUrl`, relative
  `ResourceType/id` and contained `#id` references resolve within that context.
- `--input-format bulk` reads the export's `fhir/bulk/*.ndjson` as one context.
  Automatic mode prefers bundles, then falls back to NDJSON when no bundles exist.
  Use the explicit mode to check both representations of a run.
- Unresolved local references, conflicting identities, explicit type mismatches,
  and medication reasons pointing to an invalid resource type or another patient
  are errors. Unresolved HTTP(S) references are warnings: external targets are
  never fetched. Logical identifiers are not resolved offline.
- Empty datasets, malformed JSON, non-finite JSON numbers and missing Patients
  fail. `--require-patients N` guards against an incomplete acceptance cohort.
  Input symlinks are rejected. This does not check every FHIR cardinality or datatype.

The locale comes from the run manifest when available, otherwise the default
locale is used. `--locale es` selects it explicitly for standalone exports.

## Default rules and their limits

The packaged [YAML table](../src/synthea/resources/validation/plausibility.yml)
records a source, rationale and severity for each of eighteen rules.

| Rule | Severity | What it checks |
| --- | --- | --- |
| Reference integrity | Error | Local resolution, declared types and medication-reason targets |
| Life chronology | Error | Birth before death; encounter start/end ordered and within life |
| Medication indication | Warning | Every MedicationRequest has a documented code, text or reason reference |
| Pregnancy context | Warning | Selected pregnancy-related Condition/Procedure codes versus administrative gender |
| Prostate context | Warning | Selected prostate-related Condition/Procedure codes versus administrative gender |
| Prostate cancer age | Warning | Onset below 40 warrants review |
| Oxygen saturation | Error | Selected LOINCs in percent must lie between 0 and 100 |
| Heart rate | Error | LOINC 8867-4 in `/min` must be nonnegative |
| Glucose concentration | Error | Selected mass-concentration LOINCs in `mg/dL` must be nonnegative |
| Medication after death | Error | No MedicationRequest ordered after, or still active at, death |
| Thrombolytic not long-term | Error | Alteplase is never an active MedicationRequest |
| Single SSRI | Error | At most one of sertraline, escitalopram and fluoxetine active |
| Astemizole / terfenadine withdrawn (two rules) | Error | Not ordered after withdrawal, nor active in a record that runs past it |
| Diabetic complication diagnosis | Error | A "due to diabetes" condition needs a diabetes diagnosis in the record |
| Refugee not in national service | Error | The two findings do not appear in the same record |
| Medication on the market | Error | Not ordered before the date in [medication_availability.csv](../src/synthea/resources/medication_availability.csv) |
| NSAID contraindicated | Error | No naproxen or ibuprofen during heart failure, CKD stage 4-5, or an active calcineurin inhibitor or warfarin |

Market dates are the first United States approval of the newest ingredient, in any
form. They are a floor for combinations and new dose forms, and European dates can
differ by a few years. Products older than 1981, and those the FDA archive does not
date reliably, have no date and are never reported.

### Population shares

A locale pack can add a `population_prevalence` rule naming entries of its
[population targets](population-targets.md). The Spanish pack checks daily smoking,
homelessness, problem drug use and social isolation. The share is taken over living
patients at the latest visit in the dataset. It is reported, as a warning, only when it
is outside the target's tolerance and chance would explain that less than 1% of the
time; fewer than 30 people are not judged. A cohort of 100 therefore detects gross
errors only: one homeless patient in it proves nothing.

Chronology preserves partial-date precision and compares timezone-qualified
timestamps in UTC. Only definite ordering contradictions fail. This synthetic
care policy excludes postmortem encounters; it is not a general prohibition in
FHIR. Missing patient context produces a warning and a skipped-check count.

Medication indications are optional in [FHIR R4 MedicationRequest](https://hl7.org/fhir/R4/medicationrequest-definitions.html).
Missing documentation is therefore a review warning, not proof of inappropriate
prescribing. Present reasons are not checked against a drug-indication knowledge base.
[Administrative gender](https://hl7.org/fhir/R4/patient.html#gender) does not establish
organ inventory, so gender-context rules also warn rather than reject. The
[NCI prostate cancer review](https://www.cancer.gov/types/prostate/hp/prostate-genetics-pdq)
describes disease below 40 as rare, not impossible.

Quantity bounds express physical constraints, not normal clinical intervals.
Abnormal positive values may represent disease. Unknown units, comparators and
missing values are not silently converted: skipped counts expose them, and
unknown units/comparators warn. Values and observation components are checked.
Other LOINCs and most condition codes currently have no curated clinical rule.

## Reports and coverage

Reports use `tietai.plausibility-report/v1` and include:

- Overall `passed` and `status`, total errors/warnings, unique patients and
  resource occurrences (shared resources can appear in several bundles).
- Rules with their configured bounds, source/rationale, checked/skipped counts,
  and total findings; rule-file versions and SHA-256 hashes; input-file hashes.
- `code_coverage` for sex-context, age and quantities: matched/unmatched
  occurrences and the uncovered code list. A code match does not imply the
  check could run; inspect the rule's skipped count too.
- Findings with file, resource, field path, rule and severity. `--max-findings`
  defaults to 1000, prioritizes errors, and limits detail without changing totals
  or exit status. `findings_truncated` signals omitted detail.

CI generates the same 100-patient lifetime cohort (seed 49, reference 2020-01-01,
ages 0–100) and requires zero errors. It retains the report and generation log,
including warnings and uncovered codes. Every bundled rule has a trigger fixture.
This is a reproducible regression gate, not exhaustive clinical validation.

## Extend the table

Locale packs can declare `LocalePack(validation_rules_file='validation/local.yml',
resource_root=...)`. Individual runs can add one or more `--rules local.yml` files.
All files follow [the versioned JSON schema](../src/synthea/resources/validation/rules.schema.json).
Duplicate rule IDs, irrelevant fields and invalid bounds fail before validation.
Extensions add rules; they cannot weaken existing rules by replacing their IDs.

For example, a study can add its own documented review threshold:

```yaml
schema: tietai.plausibility-rules/v1
version: 'study-1'
rules:
  - id: study-heart-rate-review
    kind: quantity
    severity: warning
    system: http://loinc.org
    codes: ['8867-4']
    units: ['/min']
    max: 180
    source: 'urn:example:study-protocol:1'
    rationale: Example study review threshold, not a universal clinical limit.
```

Choose bounds and severity from a reviewed protocol before using them as a gate.
The example is illustrative and is not part of the default table.

## Simulation corrections uncovered by the gate

The initial cohort exposed encounters ending or starting after death. Simulation
now stops later modules/states after death and honors scheduled death even with
core modules disabled. A delayed state can reveal a death within the preceding
weekly step; finalization removes care recorded beyond that death, cleans record
links and indexes, and caps encounter ends. This changes generated data near death;
retain the engine fingerprint in your dataset manifest when reproducing cohorts.
