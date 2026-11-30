# Bundled Resources

Everything listed here ships **inside the installed package**, under
`synthea/resources/`, and is found through `synthea.helpers.resources`. Nothing
needs a repository checkout or a working directory.

`resources/PROVENANCE.json` records the upstream commit, path, byte count and
SHA-256 of every file imported from the original Synthea project, so the
bundled data can be traced and re-verified (SOUP identification, IEC 62304
clause 8).

> **This file previously described resources that were not shipped** — 15
> provider CSVs, 4 payer CSVs, 14 cost tables, 7 geography files and the
> lookup tables were all documented and none were present. Most are now
> bundled; the rest are listed under [Not bundled](#not-bundled) with the
> reason. If you find a gap between this page and the package, that is a bug
> worth reporting.

---

## Summary

| Directory | Files | Size | Purpose |
|---|---|---|---|
| `modules/` | 256 JSON | ~9 MB | Disease pathways as state machines |
| `lookup_tables/` | 70 CSV | 656 KB | Stratified transition probabilities |
| `costs/` | 14 CSV | 236 KB | Encounter, medication, procedure, device costs |
| `payers/` | 4 CSV | 9 KB | Insurance carriers, plans, eligibility |
| `geography/` | 4 | 3.5 MB | ZIP codes, time zones, social determinants |
| `providers/` | 8 CSV | 8.5 MB | Hospitals, primary care, urgent care and more |
| `templates/` | 32 | ~200 KB | Clinical note and C-CDA templates |
| `physiology/` | 7 | ~100 KB | SBML circulation models |
| `locale/es/` | 12 | ~60 KB | Spain locale pack: geography, population, names, hospitals, SNS |
| `keep_modules/` | 9 | small | Priority module sets |
| Root files | 12 | ~600 KB | Growth charts, biometrics, names, schedules |
| `genomics/` | 12 | ~80 KB | Curated variant and cancer-code tables, report templates, C5 schemas, cohort patches (GO-61 genomics pack) |

---

## Disease modules — `modules/`

**256 JSON files**, of which **99 are top-level modules**; the rest are
submodules invoked through `CallSubmodule` and are not run directly.

Grouped by directory: `allergies/`, `anemia/`, `breast_cancer/`,
`contraceptives/`, `covid19/`, `dermatitis/`, `dme/`, `encounter/`, `eye/`,
`heart/` (with `avrr/`, `cabg/`, `savrepair/`, `savreplace/`, `tavr/`), `hiv/`,
`injuries/`, `lung_cancer/`, `medications/`, `metabolic_syndrome/`, `snf/`,
`surgery/`, `total_joint_replacement/`, `uti/`, `veterans/`, `weight_loss/`.

See [Module Value Forms](https://github.com/TIET-AI/tietai-synthea/wiki/Module-Value-Forms)
for how a module expresses values and durations.

## Lookup tables — `lookup_tables/`

**70 CSV files.** Every one of the 69 tables referenced by the bundled modules
is present; there are 289 references in total.

A table stratifies transition probabilities by patient and by date. Rows are
selected on `age` (an inclusive range in years), `gender`, `state`, `time` (an
inclusive range of epoch milliseconds) or any other column naming a patient
attribute. The remaining columns give that row's probability per transition
target.

## Costs — `costs/`

**14 CSV files**: base costs for encounters, medications, procedures,
immunizations, labs, devices and supplies, each with a regional adjustment
table.

> Costs are bundled but **not yet applied**. Cost and claim modelling is
> tracked in [#39](https://github.com/TIET-AI/tietai-synthea/issues/39).

## Payers — `payers/`

**4 CSV files**: carriers, insurance companies, insurance plans and eligibility
rules.

> Bundled but **not yet applied**. Coverage assignment is tracked in
> [#39](https://github.com/TIET-AI/tietai-synthea/issues/39).

## Geography — `geography/`

- `zipcodes.csv` — ZIP codes with city, state and coordinates
- `timezones.csv` — state to time zone
- `sdoh.csv` — social determinants by area
- `foreign_birthplace.json` — birthplaces for foreign-born patients

## Clinical reference data — root

| File | Purpose | Used by |
|---|---|---|
| `cdc_growth_charts.json` | Height, weight, BMI and head circumference by age and sex, with LMS parameters | lifecycle |
| `biometrics.yml` | Reference ranges for vitals and panels; adult weight change | lifecycle, disease modules |
| `names.yml` | Given and family names (English, Spanish) and street types | identity |
| `immunization_schedule.json` | CVX codes, ages due, first availability | immunizations |
| `language_lookup.json` | BCP-47 language codes | identity |
| `race_ethnicity_codes.json` | OMB race and ethnicity codes | FHIR export |
| `bmi_correlations.json` | Paediatric BMI correlations | reserved |
| `growth_data_error_rates.json` | Measurement error rates | reserved |
| `telemedicine_config.json` | Telemedicine likelihood by encounter type | reserved |
| `synthea.properties` | Default configuration | config |

## Templates — `templates/`

Clinical note (`notes/note.ftl`) and C-CDA templates.

> Templates are bundled but **not yet rendered**. Note generation is tracked in
> [#43](https://github.com/TIET-AI/tietai-synthea/issues/43); the C-CDA
> exporter does not exist.

## Genomics pack — `genomics/`

Inputs of the synthetic genomics/oncology pack (`--genomics`): `curated_variants.yaml` (+ schema),
`cancer_codes.yaml`, `templates/*.j2` (Spanish reports), `c5/*.schema.json` (copies of the Hydra C5 extraction
schemas) and `cohort_patches.yaml` (opt-in incidence-gate patches for the four cancer modules).

> Synthetic test data; the curated tables are **pending clinical geneticist / terminology owner review**. See
> [docs/genomics-pack.md](docs/genomics-pack.md).

## Physiology — `physiology/`

SBML circulation models and generator configuration.

> Bundled but **not yet executed**. The `Physiology` state is a no-op; see
> [#33](https://github.com/TIET-AI/tietai-synthea/issues/33).

---

## Locale packs — `locale/<code>/`

Data for in-tree locale packs other than the US reference pack. Each pack
directory carries its own `RESOURCES.md` with the source, reference date,
licence and transformation of every file.

- `locale/es/` — Spain: INE municipal population (Padrón, 1 Jan 2025) and age
  and sex by province (ECP, 1 Jan 2025), MIVAU urban areas, GeoNames postal
  codes, IGN coordinates, INE names and surnames, marital status and
  nationality, one fictional hospital per city, and the Sistema Nacional de
  Salud as sole payer. See [`locale/es/RESOURCES.md`](src/synthea/resources/locale/es/RESOURCES.md).

## Fetched on demand

Four upstream datasets are large enough that bundling them would grow the wheel
by an order of magnitude for data most runs never touch. They are **downloaded
on request** rather than omitted:

```bash
synthea fetch-data --list      # what is available, and whether you have it
synthea fetch-data             # everything
synthea fetch-data facilities  # just one
```

| Dataset | Size | What it unlocks |
|---|---|---|
| `demographics` | 24.7 MB | Per-city census age, sex, race and income. Without it, ages come from a built-in national distribution |
| `facilities` | 9.5 MB | Nursing, rehabilitation, home health, dialysis, hospice and surgical centres. Hospitals, primary care and urgent care are already bundled |
| `veteran-demographics` | 18.6 MB | Used only by the veterans modules |
| `fipscodes` | 2.8 MB | County FIPS codes |

Loaders look in the cache first and fall back to the bundled resources, so a run
works without any of this and improves with it.

**Nothing downloads implicitly.** Generating patients never reaches the network;
only `fetch-data` does, and a test asserts it.

The cache location follows `SYNTHEA_DATA_DIR`, then `XDG_DATA_HOME`, then the
platform default, so a shared or read-only installation still works.

---

## Licensing and provenance

All imported data comes from
[synthetichealth/synthea](https://github.com/synthetichealth/synthea), licensed
under **Apache-2.0**. See [`NOTICE`](NOTICE).

`resources/PROVENANCE.json` pins the exact upstream commit and records a
SHA-256 per file. To re-verify:

```python
import hashlib, json, pathlib
from synthea.helpers.resources import resources_root

root = resources_root()
manifest = json.loads((root / "PROVENANCE.json").read_text())
for entry in manifest["files"]:
    digest = hashlib.sha256((root / entry["path"]).read_bytes()).hexdigest()
    assert digest == entry["sha256"], entry["path"]
print(f"{len(manifest['files'])} files verified against {manifest['source_commit'][:9]}")
```

`tests/test_packaged_resources.py` runs this check, so a corrupted or
accidentally edited resource fails the build.

---

## Checking what you have

```python
from synthea.engine.module import Module
from synthea.helpers.resources import resources_root

Module.load_modules()
print(f"{len(Module.get_all_modules())} top-level modules")
print(f"resources at {resources_root()}")
```

```bash
synthea --list-modules
```

## Population target references

The US and Spain reference files added on 30 November 2026 are documented in
[population target provenance](src/synthea/resources/targets/RESOURCES.md),
including source periods, licences, transformations and limitations.
