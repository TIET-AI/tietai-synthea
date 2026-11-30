# Dirty data and identity linkage

The opt-in injector creates deliberately inconsistent FHIR records for EMPI and
data-quality testing. It operates after simulation on copies of exported records,
using its own seed. It does not change patient simulation, clean FHIR, bulk data,
CSV, population statistics or server pushes.

```bash
synthea -p 1000 -s 48 -r 20200101 --locale es \
  -c examples/dirty-data.properties -o ./output
synthea regenerate ./output/manifest.json -o ./replayed --threads 2
```

Outputs are separate from the clean dataset:

| Path | Contents |
| --- | --- |
| `dirty/fhir/*.json` | One FHIR collection per original patient, plus duplicate registration collections |
| `dirty/linkage.csv` | Every Patient registration and every perturbed clinical resource mapped to its true Patient |
| `dirty/manifest.json` | Explicit dirty-data label, locale, seed, rates, actual counts and output hashes |
| `manifest.json` | Complete regeneration recipe, with `features.dirty_data.enabled=true` and the dirty-manifest path |

All resources and collections carry the same `intentionally-dirty` tag. The tag
does not distinguish altered from untouched records. Collections omit transaction
requests, so a clean conditional-create identifier cannot silently collapse a
duplicate or reveal an identifier that was deliberately removed. These collections
are benchmark inputs; the injector does not push them to a server.

The original clean export remains available. Do not combine its Patients with the
dirty collections when counting registrations or scoring EMPI results. Dirty
collections contain the original population plus the requested extra registrations.
FHIR companions and clinical note text remain clean artifacts; this injector
perturbs structured fields and does not regenerate their contents.
Resolve relative attachment URLs against the parent output directory, which
retains those companion files.

## Configuration

Set `exporter.dirty_data.enabled=true`. All rates default to zero, and the separate
integer `exporter.dirty_data.seed` defaults to zero. Rates must be finite values
between 0 and 1. The example recipe is illustrative, not an estimate of real-world
error prevalence.

Every key below has prefix `exporter.dirty_data.`:

| Key | Deliberate change |
| --- | --- |
| `duplicate_registration` | Additional registration at a different organization, with a new local identifier and name drift |
| `name_typo` | Repeat a letter in a given name or family name |
| `name_transposition` | Swap adjacent different letters |
| `accent_stripping` | Remove combining accents from given and family names |
| `swapped_names` | Exchange given names and the entire family-name component |
| `birth_date_digit` | Change one birth-date digit while retaining a valid calendar date |
| `missing_identifiers` | Remove the Patient's identifiers |
| `postal_truncation` | Remove the final postal-code character |
| `inconsistent_sex` | Flip the structured administrative gender between male and female |
| `unit_mixup` | Swap mg/dL and mmol/L labels without converting an Observation quantity |
| `timezone_shift` | Change a timestamp's offset by two hours while retaining its wall-clock time |

Duplicate selection uses the nearest whole count, rounding halves up: 10% of
1,000 exported Patients creates exactly 100 extra Patients. Every duplicate has
name drift even if the separate typo rate is zero, and receives a different
organization. With no alternative organization in the population, the injector
creates a clearly named synthetic registration site. Duplicate collections contain
the new Patient and organization, without cloning the patient's clinical history.

Other rates are independent per-resource selection probabilities. Ineligible
fields are left alone: unaccented names cannot lose accents, missing birth dates
cannot receive digit errors, and quantities in other units are unchanged. The
manifest counts actual changes, not selections. Multiple operations may affect
one record. Administrative gender corruption is a registration-error scenario,
not an inference about sex, gender identity or clinical eligibility.

Names and addresses come from the selected locale pack. Transformations operate
on Unicode and FHIR name components without country branches; Spanish accents
and double surnames therefore retain their structure unless that operation
explicitly changes them. An outdated `HumanName.text` is removed when its structured
components change, and changed Patients have their narrative removed.

## Scoring an EMPI result

`linkage.csv` has columns `resource_type`, `record_id`, `true_patient_id`,
`duplicate_of`, `provider_id`, and semicolon-separated `perturbations`. Unchanged
Patients are included with an empty perturbation list, so the denominator is the
whole registration population. Additional rows identify perturbed clinical records.
Keep linkage separate from the benchmark inputs supplied to the matcher.

Write one prediction per Patient registration:

```csv
record_id,cluster_id
<original-patient-id>,cluster-1
<duplicate-patient-id>,cluster-1
```

```bash
python examples/score_empi.py output/dirty/linkage.csv predictions.csv
```

The example computes pairwise precision, recall and F1 from cluster counts,
without enumerating every pair. It rejects missing, extra or repeated prediction
IDs. Precision is defined as 1 when no pairs are predicted; recall is 1 when
there are no true pairs. False-positive and false-negative counts are reported
alongside those conventions.

## Reproducibility and boundaries

The same population, dirty seed and rates produce identical dirty output on one
or multiple workers. The root dataset manifest supports byte-verified replay,
including repeat runs. Even with root manifests disabled, the dirty manifest is
mandatory. The exporter owns `dirty/`; it replaces its previous files and removes
stale duplicates on a successful repeat run. Unrecognized or additional files in
that directory cause an error instead of being deleted. Failed runs invalidate
the previous success marker; retry in a new directory after a failed replacement.

When only living patients are exported, rates apply to that exported population.
Dirty output can be enabled with ordinary FHIR export disabled. It uses the current
run's staged population, not leftover FHIR files or CSV append history.

This is deliberately erroneous synthetic data, not a clean validation reference.
FHIR profile constraints and clinical plausibility checks may fail by design. The
identity linkage here does not implement the separate full latent-state/clinical
ground-truth export in issue #62, or the care-linked missingness model in #61.
