# Population reference targets

US and Spain locale packs ship versioned reference targets. A normal run writes
observed and expected values, tolerances, sample sizes, coverage, source metadata
and `pass`, `fail` or `insufficient_data` to `report/population.json`, with a
readable summary in `report/population.md`:

```sh
synthea -p 1000 -s 55 -r 20230101 --locale us -o output/us
synthea -p 1000 -s 55 -r 20200701 --locale es -o output/es
```

Locale defaults are **informational**. A discrepancy does not prevent writing a
dataset or its manifest. This feature measures gaps; parameter fitting is an
explicit [calibration command](calibration.md). Neither establishes
representativeness or provides the scorecard (#64).
Every target has a Boolean `passed`; insufficient data sets it to false, with
an explicit status instead of interpreting an empty denominator as zero.

An explicit `--targets file.yml` (or `exporter.report.targets`) replaces the
locale defaults and makes every target a required gate. A failed or insufficient
target leaves a diagnostic report and fails generation without a success
manifest. `--no-report` disables automatic comparisons and is incompatible with
explicit targets. Existing `{targets: [{metric: /population/generated, min: 1}]}`
files retain their existing JSON-Pointer bounds and failure behavior.

## File format

The bundled JSON Schema is `targets/schema.json`. Packs set
`LocalePack.targets_file` to a path relative to their resource root. No engine
change is needed for another locale. A declared missing file, wrong locale,
unknown metric, nonfinite value, duplicate ID or invalid measurement fails
before generation. External explicit files may target any locale; the source
locale remains visible in the report.

```yaml
schema: tietai.population-targets/v1
version: '1'
locale: example
targets:
  - id: example-diabetes
    label: Diagnosed diabetes in adults
    metric: condition_prevalence
    stratification: {min_age: 20, max_age: 39, sex: F, region: EX}
    selector:
      system: http://snomed.info/sct
      codes: ['44054006', '46635009', '73211009']
    window_days: null
    value: 0.1
    unit: proportion
    tolerance:
      type: absolute
      value: 0.02
      rationale: Authored example, not a reference statistic
    min_samples: 30
    min_coverage: 0.8
    definition: Living patients ever diagnosed by the reference date
    source:
      title: Fictional documentation example
      publisher: PySynthea
      url: https://example.org/targets
      reference_period: fictional
      accessed: '2026-11-30'
      licence: Apache-2.0
      licence_url: https://www.apache.org/licenses/LICENSE-2.0
```

`value` and the absolute tolerance use `unit`; proportions range from zero to
one, not zero to 100. Relative tolerance is `abs(value) * tolerance.value`.
Tolerances are explicitly authored engineering screening choices, not the
source study's confidence intervals. The default minimum is 30 measured people
and 80% coverage of eligible people. Sources and tolerances remain visible when
checks fail. National source periods are fixed snapshots, not automatically
updated or projected to a run's date.

Age bounds are inclusive completed years. Sex matches `gender` (`M`/`F`). Region
matches `region_code`, falling back to `state` if absent; values are exact,
locale-specific strings. No implicit geographic pooling or standardization is
performed. Omitted strata include all values, including unknown sex/region.

## Measurements and denominators

| Metric | Measurement |
|---|---|
| `condition_prevalence` | Fraction of living eligible people with any selected condition overlapping the lookback window. Zero days means active now; null means ever diagnosed. |
| `medication_prevalence` | Fraction of living eligible people with a prescription overlapping the window. Administrations alone do not count. An optional selector limits drugs. |
| `observation_mean` | Mean of each living person's latest numeric matching observation in the window. |
| `observation_quantile` | Linear-interpolated quantile (`quantile` between zero and one) of those per-person values. |
| `observation_fraction` | Fraction of those measured people within inclusive `threshold.min`/`threshold.max` bounds. With `value_codes` instead, fraction whose latest coded answer is one of those codes; no `observation_unit`. |
| `mortality_rate` | Deaths divided by exposure in person-years during the lookback window, clipped to each person's birth, death and exact attained-age interval. |

Observation metrics require `observation_unit` and a code selector; panel
components are included. Units must match exactly: no implicit conversion.
Text, Boolean, nonfinite, out-of-window and wrong-unit values are excluded.
Missing values reduce coverage; they never become zero or normal. Samples are
people, not visits, so frequent testing cannot inflate a patient's weight.
Mortality uses days divided by 365.25, exposes person-years separately, and
includes deaths within the window even though cross-sectional checks exclude
dead patients. It is a rate, not the proportion of lifetime records ending in
death and not a life-table probability `qx`.

The original report's lifetime condition and medication totals are unchanged.
Reference comparisons have their own definitions and contributions. Workers
stage per-patient contributions and the parent aggregates in deterministic
order, preserving results across worker counts. Missingness-enabled runs
measure the available record after observations have been removed.

## Reference coverage and limitations

US targets use CDC/NHANES diagnosed diabetes, BMI-defined obesity and recent
prescription use, plus two age-specific mortality rates derived from CDC life
tables. Spain uses the INE/Ministerio de Sanidad EESE 2020 survey for diagnosed
diabetes/hypertension, prescription use by sex, adult BMI-defined obesity and
daily smoking, plus homelessness (INE), problem drug use (EDADES) and
loneliness (Observatorio Estatal de la Soledad No Deseada).
See [source provenance](../src/synthea/resources/targets/RESOURCES.md).

Diagnosis codes are explicit lists, not a terminology-service descendant
expansion. Clinical diagnoses and prescriptions are proxies for survey answers;
prescribing does not prove medication ingestion. NHANES uses examinations while
EESE BMI uses reported height/weight. National survey populations, pack
geography, generated age mix and reference dates can differ. All-age estimates
are crude; no age-adjusted source estimate is compared to a crude simulation.
Survivor-only and death-only cohorts cannot establish mortality fidelity.

Prescription windows use recorded course starts and stops, including explicit
module stops and stated durations. Renewing an active prescription continues
the same course; an administration does not create an ongoing prescription.
Chronic orders and orders without a duration remain open until explicitly
stopped. Allowed refills do not prove dispensing or adherence and do not
automatically multiply a course's duration. Correcting these engine semantics
can change seeded trajectories as well as medication prevalence; it does not
establish population calibration. FHIR requests include known course bounds
under `dosageInstruction.timing.repeat.boundsPeriod`, with status evaluated at
the run's reference date.

GBD/IHME download data are not bundled in this version: the standard free-use
terms restrict commercial use and redistribution to commercial entities.
A separately licensed reference can use the same schema, with its actual
licence and source recorded. GBD coverage remains an explicit follow-up to #55;
these CDC/INE figures must not be described as GBD estimates.

Reports include the target-file SHA-256 and version. Explicit target files are
archived by dataset manifests, while locale files are covered by pack/resource
fingerprints and cached-input archives. Replay checks and restores those inputs
using the existing manifest mechanism.
