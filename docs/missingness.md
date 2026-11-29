# Care-process-linked missingness

Issue #61 adds optional, declared missingness scenarios for observation records.
The simulation finishes first. Selected measurements are then removed before
notes and record-based exports are produced, and their original values are saved
separately under `truth/missingness/`. Missing documentation does not change the
patient's simulated diseases, treatments or random-number stream.

```properties
# scenario.properties
generate.missingness.enabled = true
generate.missingness.seed = 61
# Optional additional YAML rules; locale rules run first.
generate.missingness.rules = examples/missingness-rules.yml
exporter.fhir.bulk_data = true
exporter.csv.export = true
```

```sh
synthea -p 100 -s 61 -r 20200101 --locale es -c scenario.properties -o missing-cohort
synthea validate missing-cohort --require-patients 100 --report missing-validation.json
synthea regenerate missing-cohort/manifest.json -o missing-cohort-replay --threads 2
```

Use a new output directory. Existing clinical outputs and CSV append mode are
rejected so an old unmasked measurement cannot remain in a new masked dataset.
Disabled mode leaves generation behavior unchanged and produces no missingness
truth files. This feature is independent of `exporter.dirty_data.enabled`; when
both are enabled, the dirty-data transform receives the already masked record.

## Declared mechanisms

These are explicit synthetic scenarios, not inferred descriptions of real
healthcare data. The distinction between missingness mechanisms follows
[Rubin's framework](https://doi.org/10.1093/biomet/63.3.581). A label alone does not
establish ignorability for a downstream model.

| Mechanism | Permitted dependency |
| --- | --- |
| MCAR | Constant probability within the selected measurement domain; no `when` context |
| MAR | Observed encounter class, age, active condition or site profile; never the removed value |
| MNAR | Must depend on the removed scalar value, optionally with the observed context above |

The US and Spain packs each ship `MAR:virtual-visit`: all observations categorised
as `vital-signs` at virtual encounters are removed. This implements the requested
test scenario; it does **not** assert that real virtual visits never document
vitals or that either country's missingness rate is 100%.

Selection is deterministic per patient seed, observation ID, rule ID and
missingness seed. It consumes no patient RNG draws and is independent of worker
count or observation traversal order. A probability is a Bernoulli trial rate,
not an exact quota, so small cohorts can differ substantially from it.

## Rules

Rules follow [`tietai.missingness-rules/v1`](../src/synthea/resources/missingness/rules.schema.json).
Each needs an ID, mechanism, probability, source and rationale. Unknown fields,
duplicate IDs, invalid probabilities, inverted bounds, and incompatible mechanism
dependencies fail before generation.

```yaml
schema: tietai.missingness-rules/v1
version: 'study-1'
rules:
  - id: laboratory-dropout
    mechanism: MCAR
    probability: 0.25
    select:
      categories: [laboratory]
    source: urn:example:study-protocol:1
    rationale: Synthetic 25% dropout benchmark, not an empirical estimate.
```

`select` can restrict categories and/or `codes: {system: URI, codes: [code, ...]}`.
All selectors must match. Codes use canonical system URIs, such as
`http://loinc.org`. Observation-level selectors remove a whole observation,
including all panel components; there is no partial-panel masking in this version.

`when` can combine:

- `encounter_classes`: generator classes such as `virtual`, `ambulatory` or
  `inpatient`, not FHIR ActCode abbreviations.
- `min_age`/`max_age`: inclusive completed years at the observation timestamp.
- `condition`: system/codes selector; at least one condition must be active at
  that timestamp. Future and already ended diagnoses do not match.
- `site_profiles`: provider `missingness_profile` when explicitly assigned by a
  scenario, otherwise the provider's `organization_type`, such as `hospital`.
  Missing providers do not match. This does not implement the future site model.
- `value: {unit: ..., min: ..., max: ...}`: inclusive scalar numeric bounds for
  MNAR only; at least one bound is required. Units must match exactly and are not
  converted. Missing/nonnumeric values and panels without a scalar do not match.

Rules are ordered: the **first matching rule owns the trial**, including when
that trial retains the observation. Later rules do not get a second chance.
Locale rules run first, followed by `generate.missingness.rules`. A custom pack
can supply its own policy through `LocalePack.missingness_rules_file` relative
to its resource root. Additional files extend, rather than override, locale IDs.
See [the example rules](../examples/missingness-rules.yml) for all three mechanisms.

## Truth, coverage and export boundaries

`truth/missingness/observations.ndjson` contains one row per removed observation
for an exported patient. Rows follow the [versioned truth schema](../src/synthea/resources/missingness/truth.schema.json):

- FHIR Patient UUID, simulation patient ID, encounter ID and original observation
  ID, allowing joins even though the observation is absent from FHIR.
- `mechanism` such as `MAR:virtual-visit`, rule ID and configured probability.
- Context at the event: age, encounter class, site ID/profile and active coded
  conditions.
- Original measurement timestamp, codes, scalar/coded value, unit, complete
  components, reference range and interpretation.

`truth/missingness/manifest.json` records the rules, source versions/hashes,
patient and observation totals, and each rule's eligible/removed counts and
observed rate. An unexercised rule has a null observed rate. The dataset manifest
flags missingness and records the truth path; external rule files are archived
for checksum-verified regeneration after the originals have been moved or deleted.

FHIR bundles, Bulk NDJSON, observation CSV rows, diagnostic-report links and
default clinical-note vitals reflect the remaining record. Record lookup indexes
are updated too. Truth is never embedded in FHIR, CSV or notes. This is a
documentation model, so latent physiology remains available internally. The
native debug JSON's `attributes`/`vital_signs`, custom note hooks and optional
physiology-based companion generators are not masked benchmark views; use the
clinical record exports above for missingness evaluation.

This truth subset does not implement #62's complete latent timelines, note spans,
adherence or causal biomarker explanations. It records the declared reason a
measurement was omitted, not a new explanation of why its underlying value arose.

## Verification

Tests cover all three mechanisms and context predicates; default virtual-visit
removal with original values retained in truth; FHIR/Bulk/CSV/note consistency;
and a 10,000-observation cohort per mechanism whose 25% configured rate is within
one percentage point. Actual generated Spanish datasets are checked across worker
counts and replayed after the custom rule file is deleted. Fixture rules are
synthetic assumptions, not population calibration evidence.
