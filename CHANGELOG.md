# Changelog

All notable changes to PySynthea are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html) over its **public API**
(the `synthea` package, the `synthea` command and `synthea.properties`).

> **Generated data is not covered by the version contract.** Fixing an engine
> defect changes what the modules produce, so the patients generated from a
> given seed can differ between any two releases. Pin an exact version when you
> need a dataset to be reproducible, and preserve its [dataset manifest](docs/dataset-manifests.md).

---

## [Unreleased]

## [1.8.0] - 2026-12-29

This minor release corrects the clinical consistency of generated records, adds
Spanish social and lifestyle rates, and extends `synthea validate`. Existing public
commands remain available. Generated records change for the same seed in every
locale: keep the original package version and manifest to reproduce an older dataset.

- Spain locale pack: urban areas of Extremadura (Cáceres, Badajoz and Mérida), with
  their population, nationality and hospital data (#148).
- Fix encounters that ended before they started (#142). `EncounterEnd` closes the
  visit its own module chain opened, not whichever visit is current, so a state
  catching up after a delay no longer closes another module's later visit. Visits
  are also no longer left open for years after another module closed the wrong one.
  Seeded outputs change: encounter periods, and care recorded during those visits.
- Clinical consistency, first part of #149. Seeded outputs change in every locale.
  - Medicines: every open course ends at death; thrombolysis for stroke is an
    administration; sinusitis, pneumonia, ear-infection and UTI antibiotics without
    a duration now have one; astemizole and terfenadine stop when withdrawn.
    `MedicationOrder` states accept a `withdrawn` date.
  - Depression, anxiety and PTSD prescribe one SSRI. Every review used to add the
    next drug, so patients took up to three at once.
  - Diabetic complications and insulin require a diabetes diagnosis.
  - Refugee background, education and exposure to partner abuse are drawn once per
    person (`synthea.world.social`) instead of at each screening. New settings:
    `calibration.social.{refugee_foreign,refugee_native,partner_abuse_women,partner_abuse_men}`.
    Locale packs can supply `education_file`; Spain does, from INE.
  - `synthea validate` gains seven error rules for the above, and rule kinds that
    compare entries of the same patient.
- Clinical consistency, second part of #149. Seeded outputs change in every locale.
  - Medicines are not ordered before their newest ingredient was approved
    (`medication_availability.csv`, 316 products, from Drugs@FDA). Patients who died
    in 1983 no longer take a drug of 1996.
  - Naproxen and ibuprofen are replaced by paracetamol, and stopped, with heart
    failure, CKD stage 4-5, a calcineurin inhibitor or warfarin
    (`medication_contraindications.yml`).
  - Persisting stable angina no longer always ends in bypass surgery: a quarter are
    revascularised, mostly by stent. New settings
    `calibration.cardiovascular.{stable_revascularisation,cabg_share}`.
  - Opioid module: people of low socioeconomic status had no branch of their own and
    fell into that of PTSD, a 50% chance of a prescription every month. They get the
    middle category's rates, and PTSD a rate with a source. Misuse starts at 18.
  - Criminal record and social isolation are drawn once per person; marital status is
    now read (it never matched, so everyone was screened as unmarried).
    Homelessness starts at 18. Spanish rates for these, for opioid misuse and for
    smoking; new `calibration.social.*` and `calibration.lifestyle.*` settings.
  - `synthea validate` checks market dates, NSAID contraindications and, for Spain,
    population shares (`population_prevalence`, a warning). Population targets accept
    `value_codes`, the share of a coded answer.

## [1.7.0] - 2026-11-30

This minor release adds dataset replay, clinical validation, population
references and calibration, optional companion media, and controlled data-quality
scenarios. Existing public commands remain available. Prescription-lifetime and
death/cutoff fixes can change generated records for the same seed; retain the
original package version and manifest when reproducing an older dataset.

- Automated population calibration (#56): bounded module declarations,
  deterministic Gaussian-process search, versioned overlays and independent-seed
  validation. Reports retain target discrepancies and fail on insufficient data
  or simulation errors. Overlays and custom modules are archived for replay.
  Explicit module/directory CLI selection now reaches the generator before loading.
- Population-quality reports distinguish recorded BMI coverage from current
  simulated BMI in a separate informational diagnostic. Reference rows expose
  missing counts, insufficiency reasons and mortality events. Existing reference
  values, tolerances and clinical-observation gates remain unchanged.
- Fix prescription lifetimes: attribute-based active-medication conditions now
  reach stop branches (including sore-throat antibiotics), renewals reuse the
  active course, and explicit stops can shorten a planned course. Active checks
  honor simulation time and code systems; administrations remain separate.
  FHIR requests expose course bounds and remain active until their planned end.
  Seeded outputs can change; this fixes record semantics without calibrating
  population targets or inferring adherence from prescriptions.
- Locale population targets (#55): schema-validated US/Spain references report
  observed versus expected values, source/licence, time window, sample size and
  coverage. Measurements distinguish current/recent conditions and prescriptions,
  per-patient lab/vital summaries and age-specific mortality exposure. Locale
  defaults are informational; explicit `--targets` retains fail-on-miss behavior.
  GBD/IHME reference data remain excluded pending redistribution rights.
- Locale packages can register export profiles through `synthea.profiles` entry
  points or the Python `register()` API (#138). `--list-profiles` lists installed
  profiles, and `--profile` accepts their codes. Built-in codes cannot be replaced;
  existing selection precedence and unknown-config fallback remain unchanged.
  Workers share the resolved profile, and dataset manifests pin its definition
  and supplying package for replay. Profile registration alone does not establish
  conformance to an implementation guide.
- Fix `python -m synthea.cli --list-locales` starting before its listing function
  was defined; module and installed-command listing paths now both work.
- Opt-in care-process missingness (#61): locale-extensible MCAR, MAR and MNAR
  scenarios remove observations after simulation and before notes/exports.
  Original values, context and declared mechanisms are retained separately in
  `truth/missingness/`, with per-rule rates and reproducible rule-file provenance.
  US and Spain packs include the virtual-visit test scenario. Existing datasets
  and CSV append mode are rejected for missingness runs to prevent stale values.
- Offline `synthea validate` (#49) checks FHIR bundles and Bulk NDJSON using
  versioned, schema-validated YAML rules with locale extensions. JSON reports
  include provenance, input hashes, severity totals and code coverage. CI requires
  zero hard violations on 100 seeded patients; contextual clinical warnings are
  reported separately.
- Stop simulation work after death, honor scheduled death without core modules,
  and reconcile care created beyond a death discovered between weekly steps.
  Finalize encounters at death or the simulation cutoff. These corrections can
  change seeded outputs, including encounter counts and resource references.
- Opt-in dirty-data injection (#48) writes separate labelled FHIR collections,
  exact-rate duplicate registrations, demographic/quantity/timestamp errors and
  `linkage.csv` for EMPI scoring. Clean exports and simulation are unchanged.
  Dirty output and its manifest reproduce across workers and dataset replay.
- Reproducible dataset manifests (#74) record engine/module/locale hashes,
  runtime versions, resolved seeds, effective options, archived inputs and output
  checksums. `synthea regenerate` verifies every output byte before publishing to
  a new directory; `synthea cite` prints a citation with an optional DOI plugin.
  Replay supports append runs and never repeats FHIR server pushes. Native JSON
  keys are sorted so equivalent configurations serialize consistently.
- Optional ECG/WFDB and DICOM Secondary Capture companion stubs (#50), linked
  to their patient, procedure/ImagingStudy and encounter in FHIR. ECGs use
  historical heart rate and active atrial fibrillation at procedure time.
  Install the `companions` extra and enable `exporter.companions.ecg` and/or
  `exporter.companions.dicom`. Files and FHIR references are deterministic
  across workers. Companion generation errors fail the run.

### Known limitations

- Population-reference outcomes remain diagnostic. US age-stratified BMI does
  not yet generalize across independent cohorts (#143); experimental overlays
  are not installed as locale defaults. Recorded-BMI coverage, prescription
  discrepancies and mortality sample gaps remain visible.
- A larger Spain cohort exposes an existing encounter chronology defect (#142):
  an end state can close a later encounter before its start. It reproduces with
  default parameters and is reported as a hard error by `synthea validate`.
- Clinical warnings, synthetic ECG/DICOM stubs and profile registration do not
  establish clinical or implementation-guide conformance. Live FHIR-server
  acceptance remains separate work (#41).

## [1.6.0] - 2026-11-28

- Close the aggregate export database before removing staging files, including
  on failure, so population exports finish successfully on Windows.
- Bulk FHIR NDJSON with portable references, shared-resource deduplication and a
  run manifest (#41). Patient, Organization and Practitioner transaction entries
  now use identifier-based conditional creates by default. This changes bundle
  request metadata; use `exporter.fhir.conditional_create=false` to reproduce
  the earlier request form. Clinical resource content and patient RNG are unchanged.
- `--fhir-url` pushes one atomic patient transaction per batch, retries transient
  failures and exits nonzero on failure. Other resources use stable PUTs on this
  push path so retries do not create extra clinical records.
- Seventeen upstream-layout CSV tables, file selection and indexed append mode
  (#42). Shared providers/payers and run-wide utilization are deduplicated.
- Default population JSON/Markdown report with lifetime prevalence, demographics,
  encounter rates, medication counts, mortality and GMF state-entry coverage
  (#44). `--no-report` disables it; `--targets` checks explicit metric bounds and
  fails the CLI when a bound is missed or a metric is unknown.
- Run exports stage per patient and finalize in the parent process, with the
  same output for sequential and multiprocessing generation.

See [population exports](docs/population-exports.md) for semantics and limits.
FHIR-server bulk-import acceptance remains unverified; these changes do not
close #41 or claim clinical calibration.

## [1.5.0] - 2026-10-18

Patients now develop the chronic diseases their modules describe, and the
population rates that differ from the real world can be set in configuration.

Before this, a 500-patient lifetime run held **no** type 2 diabetes, chronic
kidney disease, atrial fibrillation, coronary disease, stroke, cancer or
COVID-19, while **92%** of patients had pulmonic or tricuspid valve stenosis.
The modules were right; the engine that runs them was not. The same was true of
1.2.0, 1.3.0 and 1.4.x.

**Generated output changes substantially**, which is the point of this release.
A seed from any earlier version will not reproduce.

### Added - synthetic genomics and oncology pack (GO-61, #118)

- **Synthetic genomics and oncology pack** (GO-61, `--genomics`, off by default): per cancer case a
  `tietai-genomic-report` bundle, an mCODE oncology bundle, a BGZF VCF, Spanish genetic and pathology reports as PDF
  plus text twin plus C5 expected entities, an HL7 ORU message, and 16 negative fixtures; a manifest with per-file
  hashes; a Spanish-identifier PHI scan; a committed reference pack under `examples/genomics-oncology-pack/`.
  See [docs/genomics-pack.md](docs/genomics-pack.md). New modules: `export/genomics*.py`, `bgzf.py`, `vcf.py`,
  `pdfmini.py`. `--output` is now an alias of `--output-dir`.
- `--genomics-cohort` and `generate.module_patches` (opt-in): cohort enrichment of the four cancer modules.
- `jsonschema>=4.18` and `referencing` are now declared (the locked version already satisfied them).

GO-61 shipped the `EncounterEnd` fix (#119) behind an opt-in switch,
`generate.encounter_end_completes`. It is now always on - see below - and
the switch is gone; the committed reference pack was regenerated.

### Fixed - engine semantics (each now matches upstream Synthea)

- **A module stopped for good at its first `EncounterEnd`.** The state yielded
  on every run instead of once, so every check-up after the first was skipped
  and so was every diagnosis made at one.
- **`is nil` / `is not nil` were always false** - all 333 such conditions took
  the wrong branch.
- **`CallSubmodule` ran a submodule once per lifetime** and did not wait for it.
  A submodule paused at a Delay was abandoned (COVID-19 was never tested or
  diagnosed), and a finished one never ran again (kidney checks, contraception).
- **`conditional_transition` and `complex_transition`** returned nothing when no
  option matched - ending the module - and `complex_transition` pooled every
  matching option instead of taking the first. Both now fall back to the last
  option, as upstream.
- **`PriorState` without a `module`** was always false (82 conditions in 39
  modules), and `since` was ignored.
- **States after an expired Delay ran at the step time**, not the Delay's
  expiry, so short self-loops ran at half speed or less.
- **Lookup tables were matched on fractional age**, so for part of every year a
  patient fell between two bands, matched no row and got `default_probability`
  for every target: 1.0 in `vhd_ps.csv`, hence the valve stenosis.
- **`Counter` ignored `amount`**, putting diabetes onset ~17 years late.
- **`distributed_transition` rescaled probabilities to sum to 1.** They are now
  taken at face value with the remainder going to the last option, as
  upstream; an attribute-valued probability is therefore exact.
- **`virtual` was not an `EncounterClass`**, so telehealth encounters raised.
- A module leaving a routine check-up closed it for every module after it, and
  lab panels are now reconciled per draw (each weekly CBC in a long stay).
- An EHDS category document could reference its author Organization without
  containing it.

### Fixed - physiology the modules read

- **Laboratory values now follow the patient's disease state**: a port of
  upstream `LifecycleModule.calculateVitalSigns` - HbA1c, glucose, lipid panel,
  basic metabolic panel, eGFR/creatinine/microalbumin from CKD stage, and blood
  pressure from `hypertension`. HbA1c used to be recorded with no value, which
  diagnosed every patient with prediabetes as diabetic.
- **Cardiovascular risk**: a port of upstream `CardiovascularDiseaseModule` and
  its ASCVD and Framingham calculators, setting the `mi_risk`, `ihd_risk`,
  `atrial_fibrillation_risk` and `stroke_risk` the heart modules wait on.
- **Smoking**: upstream `startSmoking` / `quitSmoking`. Nothing set `smoker`,
  so every patient was a lifelong non-smoker.
- Modules reading the vital sign `BMI` now find `Body Mass Index`.
- A treated HbA1c is held at 6.0% (diabetes) / 5.0% (prediabetes) at least.
  **This deviates from upstream**, whose fixed drug effects put a lean diabetic
  on basal insulin at 3.6% for life.

### Added

- **Calibration in configuration.** Every `calibration.*` key in
  `synthea.properties` is copied onto each patient, where JSON modules read it
  as an attribute-valued probability and core modules through
  `synthea.world.calibration`. Calibrated, with sources in the file:

  | Key | Upstream | Now |
  |---|---|---|
  | `cardiovascular.ihd_risk_multiplier` | 5 | 1.5 |
  | `cardiovascular.af_risk_period_days` | 7 (timestep) | 30 |
  | `cardiovascular.stroke_risk_period_days` | 7 (timestep) | 15 |
  | `pregnancy.preeclampsia` | 0.08 | 0.038 |
  | `pregnancy.eclampsia_given_preeclampsia` / `_de_novo` | 0.08 overall | 0.0044 / 0.0001 |
  | `reproduction.exposure` | 1.0 (no gate) | 0.3 |

- `Person.age_in_years(time)`: completed years, for whole-year bands.

### Added - Spain locale pack

- **`--locale es`**: patients live in the Madrid, Barcelona, Valencia, Bilbao,
  Sevilla, Málaga and Santiago de Compostela urban areas (132 municipalities,
  MIVAU urban-area delimitation). They are drawn by INE municipal population
  (Padrón, 1 Jan 2025), and each gets a GeoNames postal code and a home near
  the IGN municipal point. Age and sex follow their province (INE ECP,
  1 Jan 2025).
- **Identity:** INE given names by sex and two surnames by frequency, Spanish
  addresses, and phone numbers in the unattributed `+34 30X` segment. DNI and
  NIE numbers carry a deliberately wrong check letter, NUSS numbers wrong
  control digits, and health-card codes a `ZZSYN` prefix. A DNI or NIE is
  assigned by the INE foreign-national share of the province. Marital status
  follows INE Censo 2024 shares. No race or ethnicity is recorded.
- **Care:** one fictional "TietAI Hospital <city>" per city treats every
  encounter of every class for that city's patients. Clinicians have
  INE-derived names and a synthetic collegiate number.
- **Coverage:** the Sistema Nacional de Salud gives universal public cover
  from birth. No Claim or ExplanationOfBenefit is produced.
- **Export:** EHDS export, `Address.country` `ES`, EUR, `Patient.communication`
  `es`, and a Spanish clinical-note template.
- **Calibration:** `calibration.reproduction.exposure = 0.22`, measured at 1.41
  births per woman aged 46-60, against 1.36-1.58 completed cohort fertility
  derived from INE.
- Provenance of every file is in `resources/locale/es/RESOURCES.md`.

### Added - generic locale-pack interface (any pack benefits)

- **Pack data files are read.** `LocalePack.data_path()` resolves a file
  against the pack's `resource_root`, and never falls back to the bundled US
  file of the same name. Loaders that read pack files:
  - geography (`geography_file`, a municipality CSV); `generate.geography.cities`
    and `.regions` narrow it for any pack;
  - demographics (`demographics_file`, population by region, sex and age band);
  - facilities (`providers_files`), which replace the US directory and support
    optional `facility_type`, `catchment` and `clinicians` columns;
  - payers and plans;
  - cost tables;
  - the note template (pack directory first, then bundled).
- **Clinicians:** `clinician_names`, `clinician_specialties` and
  `practitioner_identifier` (a `PractitionerIdentifierScheme` replacing the
  NPI). `generate.providers.clinicians_per_facility` sets staff per facility
  (default 4).
- **Coverage:** `coverage_policy` takes a
  `synthea.world.payer.CoveragePolicy`. `UnitedStatesCoverage` is the default
  and is unchanged; `UniversalCoverage` serves national systems.
  `produces_claims=False` drops Claim and ExplanationOfBenefit and keeps
  Coverage.
- **Identifiers:** pack identifiers are exported (`identifier_export_order`
  sets the order), and a scheme's `format` may return None. Practitioner
  identifiers come from the pack.
- **Calibration:** `LocalePack.calibration` applies with precedence bundled
  `synthea.properties` < pack < the user's `-c` file or `Config.set`.
  `Config.explicit_keys` and `Config.apply_defaults()` support this.
- **Race:** a pack with empty `race_categories` draws no race or ethnicity,
  and notes and exports mention none.
- **Export:**
  - `Address.country` comes from `country_code`, and Money uses `currency`.
  - `Patient.communication` falls back to the pack `language`.
  - The US Core DocumentReference category is written only under US Core.
  - IPS and EHDS patient summaries gain the optional Payers section
    (Coverage).
- **Notes:** templates receive `patient`, the facts behind the English
  sentences, so other languages can phrase them.

### Changed

- **`-c FILE` overlays the bundled `synthea.properties`** instead of replacing
  it, as the README describes. A file holding a few keys used to drop every
  other setting - including all calibration - and run on hard-coded minimums.
- **`--locale` is applied.** The option was accepted and ignored; only
  `generate.locale` worked.
- **An unknown `--state` or `--city` warns** instead of silently keeping the
  default location.
- **The US pack declares what it uses.**
  - Its facility files are the bundled directory, in the old load order.
  - The passport identifier system is the one the exporter always wrote.
  - Its geography and demographics files are now `None`. The upstream-format
    `zipcodes.csv` and census `demographics.csv` were never read, and adopting
    them would change seeded US output.

  US output is byte-identical (the golden digests in `tests/test_locale.py`
  are unchanged).

### Measured: 1,000 patients, seed 20261018, full lifetime, living adults

| | 1.4.1 | now | US reference |
|---|---|---|---|
| hypertension | 9% | 22% | ~30% diagnosed |
| type 2 diabetes | 0% | 7.6% | ~10% diagnosed |
| prediabetes | 0% | 40% | ~38% |
| chronic kidney disease | 0% | 6.1% | ~14%, mostly undiagnosed |
| ischemic heart disease | 0% | 5.7% | ~5-6% |
| atrial fibrillation | 0% | 2.1% | ~2-3% |
| stroke | 0% | 1.7% | ~3% |
| COVID-19 | 0% | 10.6% | - |
| obesity (BMI >= 30) | 0% | 20% | ~40% |
| valve stenosis | 92% | <1% | <1% |
| pregnancies per woman by 45 | - | 3.3 | ~3 |

1.4.1 figures are from the 500-patient run that found the problem.

### Known limitations

- Heart failure (0.3%) and stroke remain below survey prevalence, and obesity
  is half the US rate; these are left uncalibrated rather than tuned without a
  source.
- Pregnancy complication rates are per delivery in the literature and per
  pregnancy here, so measured pre-eclampsia per pregnancy (2%) is below the
  configured 3.8%.
- Upstream's antihypertensive effects (`htn_drugs.csv`) are not bundled, so a
  treated patient keeps an untreated blood pressure.

### Upgrade notes

- **Output changes everywhere.** Do not compare populations across this release.
- A properties file passed with `-c` now inherits every setting it omits. If you
  relied on the old behaviour, set the keys you need explicitly.
- No change to the `synthea` command options or to `Generator` /
  `GeneratorOptions`; `Person` gains `age_in_years`.

---

## [1.4.1] - 2026-09-25

Lab results now carry the interval they are read against, and the members of a
panel agree with each other. Both were reported from outside the project
([#113](https://github.com/TIET-AI/tietai-synthea/issues/113)) with
measurements, and both reproduced exactly.

**Generated output changes**, which a patch release is allowed to do: semantic
versioning here covers the public API — the `synthea` package, the command and
`synthea.properties` — and none of those changed. Generated data is explicitly
outside the version contract, as the header of this file says. A 1.4.0 seed
will not reproduce; the change is bounded and measured, see the upgrade notes.

### Added

- **Reference ranges on lab observations.** 0 of 2,529 Observations in a
  seeded run carried a `referenceRange`, and 0 carried an `interpretation`.
  Both are standard FHIR R4 elements and near-universal on a real report, so
  anything rendering a report — or scoring whether a system spotted an abnormal
  result — had to invent the interval, and its guess would not match what the
  module author had in mind when they picked the value.

  Intervals ship as `reference_ranges.json`, keyed by LOINC, with sex and age
  variants where those are clinically standard. Codes not in the file get
  nothing, which is the previous behaviour.

  These are **conventional adult intervals**. Real ranges are established per
  laboratory, per analyser and per method; nothing here is authoritative for
  interpreting a real result.

- **`interpretation` flags**, derived from the range rather than stored
  separately, so the flag and the interval printed beside it cannot disagree.
  Only `H`, `L` and `N` — never `HH`/`LL`, because a critical threshold is not
  the top of a reference interval and inventing one would put a panic flag on a
  result nobody decided was panic-worthy.

### Fixed

- **Red-cell indices contradicted each other.** MCV, MCH and MCHC are
  *definitions*, not independent measurements:

  ```
  MCV = HCT x 10 / RBC    MCH = HGB x 10 / RBC    MCHC = HGB x 100 / HCT
  ```

  The modules draw each from its own uniform range, so they disagreed: **6 of 8
  complete red-cell panels** had an MCV more than 3 fL from what their own HCT
  and RBC imply, and **7 of 8** had an MCHC more than 1.5 g/dL out. Inherited
  from upstream Java Synthea, which shares the module JSON, rather than a port
  defect.

  Fixed by deriving rather than editing 256 module files. Independent: HGB,
  MCV, MCHC. Derived: HCT, RBC, MCH. HGB and MCV are the two a module author
  actually reaches for — severity and classification of an anaemia — so
  preserving them keeps the clinical picture the module drew.

- **Globulin now equals total protein minus albumin**, and the albumin/globulin
  ratio follows from both.

- **A white-cell differential now sums to 100%**, scaled rather than clamped so
  a neutrophilia still reads as one afterwards.

- **A patient with no recorded gender lost the reference range entirely** for
  haemoglobin, haematocrit, red cell count and creatinine — the four sex-split
  codes. They now fall back to the union of both intervals, which cannot flag a
  value abnormal that either sex's interval would call normal.

### Measured, on the reporter's seed

| | 1.4.0 | 1.4.1 |
|---|---|---|
| with `referenceRange` | 0 / 2529 | 1218 |
| with `interpretation` | 0 / 2529 | 1218 |
| MCV inconsistent (>3 fL) | 6 / 8 | **0 / 8** |
| MCHC inconsistent (>1.5 g/dL) | 7 / 8 | **0 / 8** |
| flag/range disagreements | — | 0 of 1815 |

### Known limitations

Unchanged from 1.4.0 except where noted.

- **Protein fractions and the white-cell differential do not fire** in a small
  generated population. Both are correct and directly tested, but not exercised
  end to end by a generated run.
- Reference intervals cover the common CBC, metabolic, lipid and vital-sign
  codes. Of the 174 distinct LOINC observation codes the modules use, the less
  common ones have no interval and so carry no flag.
- There is still **no clinical plausibility validator** as a CLI command or CI
  gate ([#49](https://github.com/TIET-AI/tietai-synthea/issues/49)). A checker
  of that shape would have caught this class of problem before a user had to.
- The United States is still the only locale pack; `SupplyDelivery` still never
  appears ([#101](https://github.com/TIET-AI/tietai-synthea/issues/101)); the
  population is still plausible rather than calibrated (#55, #56).

### Upgrade notes

- **Output changes.** A 1.4.0 seed does not reproduce. The change is bounded
  and was measured before it was accepted: same resource count, same UUIDs,
  only Observations altered — 298 gained the two new elements and 15 values
  were recomputed per three patients. Nothing else in the record moved.
- If you are storing lab values and comparing them across versions, the
  red-cell indices, globulin and differential percentages will differ. They
  differ because they were wrong.
- No change to the `synthea` command, its options, or the `Generator` /
  `GeneratorOptions` / `Person` API.

---

## [1.4.0] - 2026-09-20

The generator stops being American by construction. Localisation is a pluggable
pack, export profiling is selectable, and the configuration file does what it
says.

**A seed reproduces a 1.3.0 population exactly.** This is the first release
where that is true — every earlier one changed generated output. Verified by
comparing the SHA-256 of every bundle from a seeded run against v1.3.0.

### Added

- **Pluggable locale packs** (#45). Everything country-specific — names,
  addresses, identifiers, coverage, currency, coding conventions, note
  language — now lives in a locale pack, so using the generator outside the
  United States no longer means forking it.

  ```
  synthea --list-locales
  synthea -p 100 --locale us
  ```

  Two rules keep the seam honest, and both are enforced by test: **the engine
  never branches on a locale code**, and **a pack needs no engine change to
  exist**. Packs are discovered through the `synthea.locales` entry point, so
  one can ship to PyPI independently of this project.

  The United States is the reference pack and still the only one. Identity,
  identifiers and conventions read from the pack; demographics, providers,
  payers, costs and the export profile are the next migration. Spain is #46.

  `docs/writing-a-locale-pack.md` is the developer guide.

  Two interface decisions a reader will otherwise ask about. Names come from a
  *function*, not name lists, because name structure is not universal — Spain
  uses two surnames, Iceland uses patronymics, and some cultures do not split a
  name into given and family at all; a list-based interface would have quietly
  forced every country into the American shape. And an empty `race_categories`
  means *this locale does not record race*, which is the common case worldwide;
  the exporter omits the extension rather than mapping a population onto OMB
  categories, which would be inventing data that then looks authoritative.

- **Selectable export profiles** (#47). Profiling was a single boolean,
  `exporter.fhir.use_us_core_ig`. There are now four:

  | | |
  |---|---|
  | `us-core` | the default, and what every previous release produced |
  | `ips` | International Patient Summary: one Composition-led document |
  | `ehds` | EHDS priority categories: one document per category |
  | `none` | valid R4 with no profile claims |

  ```
  synthea -p 100 --profile ips
  ```

  Selection is by specificity: `exporter.fhir.profile`, else the locale pack's
  default, else US Core. A Spanish locale should produce IPS without the
  operator having to know to ask, but an operator who does ask wins.

  **Required IPS sections are emitted even when empty**, carrying `nilknown`
  and "No known allergies". An absent allergies section means "we did not
  look", which is a different and more dangerous thing to tell a clinician
  than "none known". Optional sections are still omitted.

  An empty EHDS category produces no document at all — an empty discharge
  report is noise, not a document. Every document's references are closed over
  its own bundle, so it stands alone for whoever receives it.

- **`synthea --list-locales`** and **`--locale`**, **`--profile`**.

### Fixed

- **Nine configuration keys were recognised, accepted without error, and read
  by nothing** (#106). Setting `exporter.only_living = true` got you deceased
  patients anyway, with no warning. Silence is the worst of the three possible
  behaviours: worse than working, and worse than refusing.

  Now working: `generate.geography.state` / `.city` /
  `.use_demographics`, `generate.modules.enabled` / `.disabled`,
  `generate.reference_year`, `exporter.only_living`, and
  `exporter.fhir.server_url` (which now really posts bundles, with failures
  logged rather than fatal — a long generation should not be lost because a
  server went away).

  A city without a state is ignored with a warning, because city names are not
  unique across states. Core lifecycle modules survive a module filter, or
  patients would lose their identity, growth and vital signs. A filter that
  matches nothing warns rather than silently producing patients with no
  disease — that is a typo, not an instruction.

- **Race and ethnicity extensions no longer depend on the profile alone.** Both
  the profile and the locale must want them, so a locale that records no race
  emits none.

### Changed

- `exporter.fhir.use_us_core_ig = false` now resolves to the `none` profile.
  It means what it always meant; existing configuration files keep working.
- The shipped `synthea.properties` documents every key that works, so the file
  is the reference rather than the wiki.

### Known limitations

Unchanged from 1.3.0 except where noted.

- **The United States is still the only locale pack.** The architecture exists;
  adding a country is now writing a pack rather than forking the generator, but
  nobody has written one yet (#46).
- Demographics, providers, payers and costs still read their bundled files
  directly rather than through the pack. That is the next migration.
- `exporter.append_mode` is still inert. It only means something with a CSV
  exporter (#42).
- **`SupplyDelivery` still never appears** — no bundled module reaches a
  `SupplyList` state (#101).
- The population is still plausible rather than calibrated: mortality is a
  fitted hazard, not a life table, and obesity is under-represented (#55, #56).
- No NDJSON bulk export (#41), no CSV exporter (#42), no module coverage
  report (#44).

### Upgrade notes

- **Output does not change.** A 1.3.0 seed reproduces the same population, for
  the first time in this project's history. If you pinned 1.3.0 to keep a
  dataset reproducible, you can move to 1.4.0 without regenerating.
- No change to the `synthea` command's existing options or the `Generator` /
  `GeneratorOptions` / `Person` API. `--locale`, `--list-locales` and
  `--profile` are new.
- If you set any of the nine configuration keys above expecting them to work,
  **they now do** — which may change your output. That is the point, but it is
  a behaviour change worth knowing about before you run a large job.

---

## [1.3.0] - 2026-09-20

Records now say **where care happened, who gave it, who paid for it, and what
the clinician wrote**. 1.2.0 gave patients an identity and a body; this gives
the record around them.

A generated bundle carries 23 resource types, against 9 the 1.2.0 exporter
could emit.

Five of the eight [M2 milestone](https://github.com/TIET-AI/tietai-synthea/milestone/2)
tickets are closed (#37, #38, #39, #40, #43).

Measured on a 10-patient run, ages 0–90:

| | |
|---|---|
| resource types | 23 |
| encounters | 416 |
| clinical notes | 416, none empty |
| claims / EOBs | 416 / 416 |
| dangling references | 0 |
| FHIR validation issues | 0 |
| JSON nulls | 0 |

### Added

- **Real facilities and clinicians on every encounter** (#38, #37). Encounters
  had no provider at all: the manager looked for facility data that was never
  bundled, fell back to three hard-coded clinics, and no encounter ever
  referenced them. A record could not answer the most basic question asked of
  it — where did this happen, and who saw the patient.

  50,000 real facilities now ship (8.5 MB; the wheel goes from 2.0 MB to
  5.2 MB). A patient keeps one primary care practice and largely one clinician;
  other encounters go to the nearest facility of the type they need, because a
  random facility per encounter produces a history that looks nothing like a
  real patient's. Bundles carry `Organization`, `Location`, `Practitioner` and
  `PractitionerRole`.

  The rest — nursing, rehabilitation, home health, dialysis, hospice, surgical
  centres and 45 MB of census data — is fetched on request:

  ```
  synthea fetch-data --list
  synthea fetch-data facilities
  ```

  Loaders read the cache first and fall back to what is bundled, so a run works
  without the download and improves with it. **Nothing downloads implicitly**:
  generating patients never reaches the network, and a test asserts it by
  making `urlopen` raise during a run.

- **Insurance, costs and claims** (#39). The payer and cost tables had shipped
  since 1.2.0 and nothing read them: every patient was uninsured and every
  encounter free. Patients now hold coverage across a lifetime, care is priced
  from the bundled cost tables with a triangular draw over the published
  low/mode/high, and the cost is split between payer and patient **at the time
  of care** rather than at export. Bundles carry `Coverage`, `Claim`,
  `ExplanationOfBenefit` and an `Organization` per insurer.

  Eligibility is deliberately simplified — age and socioeconomic status, not
  means testing — and says so at the point of use. Doing it properly is #55.
  The resulting payer mix (private 75% / Medicaid 20% / Medicare 5%) is
  asserted against bounds by test so the simplification cannot drift unnoticed.

- **Clinical notes** (#43). `templates/notes/note.ftl` shipped from the Java
  port and was never used, so records had no free text at all. It is ported to
  Jinja2, and every finished encounter now has a note: chief complaint, history
  of present illness, social history, allergies, medications, vitals, and an
  assessment and plan.

  Notes export as a `DocumentReference` (base64 `text/plain`, category
  `clinical-note`, linked to its encounter) and, with `exporter.text.export`,
  as one text file per patient. `generate.clinical_notes` defaults to **true**;
  `exporter.text.export` used to raise `NotImplementedError` and now works.

  `notes.set_post_processor` is the seam for an external service to rewrite
  notes in a clinician's voice. Nothing in this package calls out to one.

- **The rest of the record** (#40). The model had held allergies, care plans,
  reports, devices and supplies since the port, and the exporter emitted none
  of them. Adds `AllergyIntolerance`, `CarePlan`, `Goal`, `CareTeam`,
  `DiagnosticReport`, `Device`, `SupplyDelivery` and a run-level `Provenance`.

  Resource ordering is now part of the contract: a transaction bundle is
  applied in order, so goals and the care team are emitted before the CarePlan
  that references them, reports after their Observations, and the Provenance
  last because it targets everything else.

  Device UDIs are derived from the record's own id — stable across a run, built
  from synthetic parts only, so they cannot collide with a registered UDI.
  `Provenance` records that the data was generated and by what version, so a
  consumer mixing synthetic and real data can tell them apart **from the record
  itself** rather than from where the file came from.

### Fixed

- **Timed deaths were wrong by orders of magnitude, and cut lives short**
  (#81). The `Death` state ignored the time unit and multiplied every quantity
  by 365, so `{"quantity": 1, "unit": "days"}` scheduled death a year out; 29
  of the 35 `Death` states carrying a delay use months, days, weeks or hours.
  A scheduled death also killed the patient immediately, so a module saying
  "expected lifespan 4 to 10 years" ended the simulation on the spot and the
  years of care in between were never generated. Death is now scheduled and
  carried out when it arrives, earliest schedule winning.

- **Record lookups were quadratic** (#71). `has_active_condition`,
  `has_active_medication`, `has_active_careplan` and `get_latest_observation`
  each scanned the whole record, and the logic engine calls them on every
  timestep for every module — so cost grew with the square of the record size,
  and 1.2.0 had made records far larger. Entries are now indexed by code as
  they start and removed as they end. 6 patients aged 40–85: **24.10 →
  14.76 s/patient**.

- **Lookup-table matching was 88% of the cost of generating a patient** (#71).
  `LookupTableTransition` re-read every cell of every candidate row on every
  lookup — stripping, splitting on `-`, calling `float` — for a few hundred
  rows, once per module per timestep. Tables are compiled once now. A profiled
  3-patient run went **221s → 29.8s**, a 7.4× speedup; the test suite dropped
  from 305s to 200s.

  Equivalence is not assumed: 30 differential tests check the compiled matcher
  against an unoptimised reference implementation of the same rules, and a
  sweep of all 70 shipped tables (2800 lookups, randomised patients) found zero
  disagreements.

- **`time` selectors threw for any patient born before 1970 on Windows.** The
  matcher called `time.timestamp()`, which raises `OSError` for pre-epoch dates
  there. The COVID-19 modules stratify by epoch-millisecond windows, so every
  timestep of every such patient was throwing and being swallowed as a module
  warning.

- **Coverage churned about 65 times per lifetime.** The annual plan-switch
  check ran on every timestep rather than once a year. Median is now 2 periods
  per patient.

- **`Claim` and `ExplanationOfBenefit` referenced a `Coverage` that was not in
  the bundle** when a patient had priced care and no coverage history. A FHIR
  server would reject the bundle, or accept it with a reference that silently
  does not resolve. A self-pay `Coverage` is emitted for that case.

- **`Provenance.recorded` used wall-clock time**, which broke export
  reproducibility: two runs of the same seed produced different bundles. It
  takes the latest time in the patient's own record.

- **Jinja's `trim_blocks` silently joined list items** that ended in a block
  tag, so every list in a note rendered as one run-on line.

- **A patient on their first birthday was written up as eleven months old.**
  `age_at` divides days by 365.25, giving 0.9993 years; the note uses calendar
  arithmetic.

### Changed

- `generate.clinical_notes` now defaults to `true` (was `false`).
- `exporter.text.export` is implemented; setting it no longer raises.
- The wheel grows from 2.0 MB to 5.2 MB with the bundled facility data.
- Bundles hold substantially more resources per patient, so exported files are
  larger.

### Known limitations

- **`SupplyDelivery` never appears in a generated run.** No bundled module
  reaches a `SupplyList` state — instrumented across 20 patients, entered zero
  times — and its predecessor states are not reached either, which means whole
  branches of eleven modules never execute. The builder is implemented and
  tested directly. Tracked as #101; it belongs with the module-coverage work in
  #44.
- **`Goal` needs a population of roughly 20 to appear**, because few modules
  attach goals to a care plan.
- Insurance eligibility is age and socioeconomic status, not means testing
  (#55). Adjudication takes a copay then coinsurance; it does not run a
  deductible down over the plan year or stop at an out-of-pocket maximum.
- **Mortality is still a fitted parametric hazard, not a published life table**
  (#55), and **obesity is still under-represented** — mean adult BMI 27.2
  against a real 29.7, 17% obese against 42% (#55, #56). Unchanged from 1.2.0.
- No NDJSON bulk export (#41), no CSV exporter (#42), no population statistics
  or module coverage report (#44).
- 45 MB of census data is still not bundled; see `RESOURCES.md` and
  `synthea fetch-data --list`.
- Generation costs roughly 3.7 s per patient across all modules for ages 0–90,
  including the expanded export (#71).

### Upgrade notes

- **Output changes again.** A seed does not reproduce a 1.2.0 population, and
  bundles carry many more resources. Pin an exact version for any dataset you
  need to regenerate.
- **Notes are on by default.** Set `generate.clinical_notes = false` if you do
  not want `DocumentReference` resources in your bundles.
- No change to the `synthea` command's existing options or the `Generator` /
  `GeneratorOptions` / `Person` API. `synthea fetch-data` is new.
  `exporter.csv.export` and `exporter.ccda.export` still raise
  `NotImplementedError` at start-up.

---

## [1.2.0] - 2026-09-19

Patients now have an identity, a body that grows and ages, routine care, and a
FHIR export that validates. 1.1.0 made the engine faithful to the modules; this
makes the records it produces usable.

Eleven of the thirteen [M1 milestone](https://github.com/TIET-AI/tietai-synthea/milestone/1)
tickets are closed.

### Added

- **Core lifecycle** (#30). The engine tried to import five core modules and
  swallowed the failure; none existed. Patients now get a name, street address,
  telephone, email and four typed identifiers at birth, from the bundled
  `names.yml`. Exported files are no longer called `Unknown_Person_*`.

  Identifiers cannot collide with real ones by construction: social security
  numbers use the never-issued `999` area, telephones the reserved `555`
  exchange, emails the reserved `example.com` domain.

- **Growth from the CDC charts** (#30). Each patient holds one height and one
  weight percentile for life, evaluated through the charts' LMS parameters, so a
  child's measurements are correlated across their whole childhood instead of
  being redrawn at every visit. Adult height fixes at 20; adult weight gains,
  plateaus at 49 and declines from 60.

- **Vital signs** (#30). Blood pressure, heart rate, respiration rate and oxygen
  saturation each timestep, from the reference ranges in `biometrics.yml`, and
  never overwriting a value a disease module has already set.

- **Background mortality** (#30). Previously a patient died only if a module
  killed them, so populations contained implausible numbers of centenarians.

- **Routine check-ups** (#29) at age-appropriate intervals, with vitals recorded
  at each. This is what a `wellness` Encounter state attaches to.

- **Immunizations** (#31). The bundled schedule, which nothing had ever read,
  administered at check-ups. A vaccine licensed after a patient's birth is not
  backdated. The `Vaccine` state, previously a no-op, now records module-driven
  vaccinations.

- **Imaging studies** (#33). The `ImagingStudy` state was a no-op, so 39 states
  across 19 modules produced nothing. Studies, series and instances now carry
  real DICOM UIDs under the `2.25.` arc.

- **Reference data** (#37). 70 lookup tables, 14 cost tables, 4 payer tables and
  geography, with `PROVENANCE.json` pinning the upstream commit and recording a
  SHA-256 per file.

- **FHIR validation gate** (#35). `synthea.export.validation` checks a bundle
  against the R4B models in `fhir.resources`, and the suite fails on any invalid
  resource, any null, or any reference that does not resolve.

### Fixed

- **The FHIR export was never valid** (#35). Every bundle this project has
  written was invalid R4:

  | | Was | Now |
  |---|---|---|
  | `Encounter.class` | `AMBULATORY`, the enum name upper-cased | An ActCode: `AMB`, `EMER`, `IMP`, `HH`, `VR` |
  | `Coding.system` | `SNOMED-CT`, `RxNorm`, `CVX` | A URI |
  | Open periods | `"end": null` | Absent |
  | dateTimes | No timezone | UTC offset |
  | `Quantity.code` | Display unit | UCUM symbol |
  | `Observation.category` | Any string | One of nine valid codes |
  | `Condition.category` | Absent | Present |
  | Coded observation values | A bare `Coding` | A `CodeableConcept` |
  | `fullUrl` | `urn:uuid:` plus a 16-character hash | A real UUID |

  The coding system was the worst of these: every code was correct and
  simultaneously unresolvable by any server.

- **The bundled reference data never shipped** (#37). A blanket `*.csv` in
  `.gitignore`, presumably added to keep generated output out of the repository,
  silently excluded every provider, payer, cost and lookup table. They were
  documented for a year while never being committed, so all 289 lookup-table
  references fell back to a default probability and the age, sex, state and date
  stratification did nothing.

  `LookupTableTransition` could not have read them anyway: it looked for
  `age_min` and `age_max` columns, and the real tables stratify on an age
  *range*, a state name, an epoch-millisecond window or a patient attribute.

- **Module-set vital signs never reached the record** (#32). They lived only on
  the person object, invisible to every exporter. This is why observations
  reading a vital sign exported with no value.

- **Medication detail was ignored** (#28). `prescription` (400 uses),
  `administration` (145) and `chronic` (336) were dropped, so prescriptions had
  no dosage or refills. A drug given during a visit is now a
  `MedicationAdministration`, not a request for a drug, and `reason` resolves to
  the condition being treated instead of free text no consumer could resolve.

- **Three condition types always returned false** (#32), so modules silently
  took the wrong branch: `Active Allergy` (24 uses), `At Least` and `At Most`
  (13 uses). `PriorState` now honours its `within` window.

- **The configuration promised output it could not produce** (#36). Enabling the
  CSV exporter raised an `ImportError` from deep inside start-up; C-CDA was
  accepted and silently did nothing. Both now fail immediately with a message
  naming the tracking issue.

- **The package would not install on Python 3.14** (#85) despite the whole suite
  passing there. The version ceiling was an untested assumption; it is gone, and
  3.14 is in the CI matrix.

- Ages came from a uniform draw between the requested bounds; they now follow
  the demographic distribution, and birthdays are spread across the year.

- `Patient.gender` reported `female` for any non-male patient, including unknown.

### Changed

- Core modules run first, in a defined order, because disease-module logic reads
  the attributes they set. `generate.core_modules = false` turns them off.
- An `ImportError` in a core module is now logged rather than swallowed. That
  silence is how a missing lifecycle went unnoticed for a year.
- Unknown distribution kinds, time units, code systems and condition types log
  once per process instead of failing silently.
- `Person` carries a `uuid` alongside its `id`, derived from the seed.
- The wheel grows from 863 KB to 2.0 MB with the bundled reference data.

### Known limitations

- **Mortality is a fitted parametric hazard, not a published life table.** It
  gives life expectancies of 75.3 and 80.5 years and a test asserts that, but
  survival curves from this generator are plausible, not authoritative. Real
  life tables are #55.
- **Obesity is under-represented**: mean adult BMI 27.2 against a real 29.7, and
  17% obese against 42%. `biometrics.yml` gives adult weight change without a
  unit; read as kilograms per year it produced a mean BMI of 32 with two thirds
  obese, so it is read as pounds. Calibrating properly is #55 and #56.
- 68 MB of upstream data is deliberately **not** bundled: per-city census
  demographics, veteran demographics, the provider directory and county FIPS
  codes. Nothing in this version reads them. See `RESOURCES.md` and #37.
- Encounters are not linked to a provider or clinician (#38); there is no
  insurance, cost or claim modelling (#39); there are no clinical notes (#43).
- `Death` states still ignore the time unit and read every quantity as years
  (#81).
- Generation costs roughly 3.6 s per patient across all modules (#71).

### Upgrade notes

- **Output changes completely again.** A seed does not reproduce a 1.1.0
  population. Pin an exact version for any dataset you need to regenerate.
- No change to the `synthea` command, its options, or the `Generator` /
  `GeneratorOptions` / `Person` API. Enabling `exporter.csv.export` or
  `exporter.ccda.export` now raises `NotImplementedError` at start-up instead of
  an `ImportError` or silence.

---

## [1.1.0] - 2026-09-19

The first release of the engine-correctness work. Four defects in the Generic
Module Framework (GMF) engine meant large parts of every bundled module were
silently doing nothing. Records generated by 1.0.1 were far sparser and far less
coherent than the modules describe.

### Fixed

- **All randomness now comes from the patient's own generator.**
  States, transitions and delays drew from the global `random` module, so a seed
  did not reproduce a patient and `--threads 4` produced a different population
  on every run. Record identifiers came from `uuid.uuid4()`, which reads system
  entropy, so even two sequential runs with the same seed differed byte for byte.
  Each patient's seed is now derived from `(population seed, index)`, making
  patient *N* identical however many patients ran before it.
  (#34, PR #79)

- **Delays did not delay.** `DelayState` read its duration from a nested `delay`
  key. Not one of the 534 Delay states in the bundled modules has one — they all
  put `exact` / `range` / `distribution` on the state itself. Every delay
  therefore resolved to zero, so a "wait five years before the next screening"
  step advanced a single timestep and disease progression ran at the speed of the
  simulation clock.
  (#27, PR #80)

- **Value distributions were ignored.** `Observation`, `VitalSign`, `Symptom`,
  `SetAttribute` and `Delay` understood only the `exact` and `range` forms.
  The `distribution` block (about 420 uses), `value_attribute`, the observation
  `attribute` and `vital_sign` sources and the `Symptom` probability gate were
  all dropped, so observations exported with no value. Observations carrying a
  value rose from 31% to 67% of those produced.
  (#27, PR #80)

- **Condition onsets were discarded.** `ConditionOnset` read `target_encounter`
  as the name of a person attribute; in GMF it names an Encounter *state*. The
  lookup always missed, so all 263 ConditionOnset states carrying a
  `target_encounter` recorded nothing, as did the 22 AllergyOnset states. Onsets
  occurring with no visit in progress were dropped too. Conditions recorded rose
  from 57 to 344 over 20 seeded patients.
  (#25, PR #82)

- **Nothing ever ended.** `ConditionEnd`, `MedicationEnd`, `CarePlanEnd`,
  `AllergyEnd` and `DeviceEnd` only resolved the `referenced_by_attribute` form;
  referring to the start state by name, or to the entry's codes, hit a `pass`
  stub. 250 end states did nothing, so chronic conditions never resolved,
  antibiotics never stopped and care plans ran forever.
  (#26, PR #83)

- **Parallel generation reported nothing and was needlessly slow.** Worker
  results were discarded, so `--threads N` always reported zero patients
  generated, and a whole `Generator` was pickled for every patient rather than
  built once per worker.
  (#34, PR #79)

### Added

- **Onset and diagnosis are now distinct events.** A condition is recorded when
  it starts and linked to the encounter that diagnoses it when that visit
  happens, so the record carries a true onset date that can precede the
  diagnosis date. Conditions whose diagnosing visit never occurs stay
  undiagnosed, as they would in life.
  (#25, PR #82)

- `synthea.engine.values` — one resolver for every GMF value form, with the
  distribution kinds the modules use (EXACT, UNIFORM, GAUSSIAN with optional
  `min`/`max` clamping, EXPONENTIAL) and the `round` flag.
- `synthea.helpers.rng` — `derive_seed`, `resolve_seed` and `random_seed` for
  reproducible seed derivation.
- `HealthRecord.attach`, `register_state_entry`, `find_by_state` and
  `find_by_codes` — finding record entries again by the state that created them
  or by their codes.
- 72 new tests (`test_determinism`, `test_values`, `test_diagnosis_timing`,
  `test_end_states`), bringing the suite to 126.

### Changed

- **Unsupported input now reports itself.** Unknown distribution kinds and time
  units log a warning once per process and fall back, instead of silently
  producing zero.
- `GeneratorOptions.end_date` defaults to `None` and resolves to
  `reference_date`. Previously both defaulted independently to "now", so setting
  only `reference_date` (as `GeneratorOptions.from_args` does) silently simulated
  to the present instead. Code that set `end_date` explicitly is unaffected.
- `ProviderManager` accepts a `seed` so clinician generation is reproducible and
  separate from the patient stream.
- `HealthRecord.condition_start` and `allergy_start` accept `attach`, controlling
  whether the entry links to the encounter in progress.

### Known limitations

Carried forward and tracked; none is a regression. See the
[M1 milestone](https://github.com/TIET-AI/tietai-synthea/milestone/1).

- No core lifecycle module. Patients have no names, addresses or identifiers,
  ages are drawn uniformly rather than from census data, and there is no growth,
  no vital signs and no natural mortality. (#30)
- `wellness: true` on an Encounter is ignored, so chronic-disease modules open
  their diagnosing encounter at the start of life rather than at a check-up. (#29)
- `VitalSign` states set a value on the patient but do not record an Observation,
  which is why observations sourced from vital signs still export without a
  value. (#32)
- Medication `prescription`, `administration` and `chronic` details are ignored,
  so MedicationRequests carry no dosage or refills. (#28)
- `ImagingStudy`, `Vaccine` and `Physiology` states are no-ops. (#33, #31)
- FHIR output is not yet valid R4 or US Core: encounter class codes, null
  fields, missing timezones, non-UCUM units, and only six resource types. (#35)
- The bundled provider, payer, cost, lookup-table and geography data described
  in `RESOURCES.md` is not all present, and enabling the CSV exporter raises an
  import error. (#36, #37)
- `Death` states ignore the time unit and read every quantity as years. (#81)
- Generation is roughly 3.6 s per patient across all modules now that delays
  hold patients for the modelled duration. The record lookup helpers scan the
  whole record on each call, which is quadratic in record size. (#71)

### Upgrade notes

- **Output changes completely.** Do not expect a seed to reproduce a 1.0.1
  population. Both the seed derivation and the resource identifiers changed, and
  the modules now produce substantially more of the record they describe.
- No change to the `synthea` command, its options, `synthea.properties`, or the
  `Generator` / `GeneratorOptions` / `Person` API beyond the `end_date` default
  noted above.

---

## [1.0.1] - 2026-07-06

### Fixed

- `-o` / `--output-dir` was ignored and output always went to `./output/`. (#21)
- The generator logged "Loaded 0 modules" despite 99 modules being available. (#22)

## [1.0.0]

Initial packaged release: Python-native Synthea engine, 99 bundled modules,
FHIR R4 and JSON export, published to PyPI as `tietai-synthea`.

[Unreleased]: https://github.com/TIET-AI/tietai-synthea/compare/v1.8.0...dev
[1.8.0]: https://github.com/TIET-AI/tietai-synthea/compare/v1.7.0...v1.8.0
[1.7.0]: https://github.com/TIET-AI/tietai-synthea/compare/v1.6.0...v1.7.0
[1.6.0]: https://github.com/TIET-AI/tietai-synthea/compare/v1.5.0...v1.6.0
[1.4.1]: https://github.com/TIET-AI/tietai-synthea/compare/v1.4.0...v1.4.1
[1.4.0]: https://github.com/TIET-AI/tietai-synthea/compare/v1.3.0...v1.4.0
[1.3.0]: https://github.com/TIET-AI/tietai-synthea/compare/v1.2.0...v1.3.0
[1.2.0]: https://github.com/TIET-AI/tietai-synthea/compare/v1.1.0...v1.2.0
[1.1.0]: https://github.com/TIET-AI/tietai-synthea/compare/v1.0.1...v1.1.0
[1.0.1]: https://github.com/TIET-AI/tietai-synthea/compare/v1.0.0...v1.0.1
[1.0.0]: https://github.com/TIET-AI/tietai-synthea/releases/tag/v1.0.0
