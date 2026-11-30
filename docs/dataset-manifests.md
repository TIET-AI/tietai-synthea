# Reproducible datasets

Every successful `synthea` generation run writes `manifest.json` in its output
directory. Keep it together with the hidden `.synthea-inputs/` directory. The
manifest records the recipe and output checksums; the archive preserves external
inputs needed to replay it.

```bash
synthea -p 10 -s 74 -r 20200101 -o ./dataset
synthea cite ./dataset/manifest.json
synthea regenerate ./dataset/manifest.json -o ./dataset-replayed --threads 2
```

Without `-o`, regeneration uses a sibling directory named `<original>-regenerated`.
The destination must not exist. Replay checks the engine, resources, locale and
runtime first, generates in a temporary directory, and compares the SHA-256 and
size of **every file** before moving the verified result into place. A mismatch
fails with an error and removes the temporary output. No existing destination is
overwritten.

Successful replay copies the original manifest unchanged, including its original
generation timestamp and worker count, so the complete directory is byte-identical.
`--threads` may change the replay worker count without changing those provenance
fields. Two independently generated datasets have their own timestamps; their
manifest bytes will therefore differ even when their output checksums agree.

## Recorded evidence

The versioned `tietai.dataset/v1` JSON format contains:

- The resolved export-profile definition, implementation source fingerprint,
  discovery entry point and supplying package versions, including dependencies
  in the recorded environment. A changed or missing profile prevents replay.

- Engine version and hashes of its Python source, bundled resources and modules.
- Locale definition, behavior source hashes, package versions and resource hashes.
- Python version and active dependency versions, including companion dependencies
  when enabled. Development tools are excluded.
- Resolved population seed, clinician seed option, reference/end dates, enabled
  modules and effective generation/export options. Runs without `--seed` resolve
  and record one seed before initializing the generator.
- Archived module patches, target files, patient-selection files, optional
  downloaded data, and an explicitly configured genomics reference directory.
- Archived external missingness rules, with the enabled flag and truth manifest
  path recorded for [care-process scenarios](missingness.md).
- Initial output files and append indexes, enabling replay of an append run.
- Generation timestamp, patient counts, population-report checksum, dirty-data
  enablement and manifest path, and explicit status for pending truth and scorecard features.
- Per-file SHA-256/size and a `dataset_id` computed from that inventory. The root
  manifest itself is excluded from the inventory to avoid a circular hash.

The population report remains `report/population.json`; it is not a clinical
validation scorecard. [Dirty-data output](dirty-data.md) and [missingness
scenarios](missingness.md) are opt-in. Missingness exports removed-observation
truth only; full clinical truth export and the scorecard remain pending features.

Use a dedicated output directory. The archive retains **all pre-existing files**
there, including files needed for append mode, and can materially increase storage
use. Input blobs are addressed by content hash and deduplicated. Preserve hidden
files when copying a dataset. Symlinks and paths escaping the dataset are rejected.

FHIR server URLs and credential-like configuration keys are omitted. The manifest
records whether the original run requested a server push, but replay never posts
to a FHIR server. External input files are archived verbatim: use synthetic inputs
and review them before sharing the output directory.

## Compatibility and limits

Keep the exact engine installation, locale pack, Python version and dependencies
alongside long-lived datasets. A manifest describes these requirements; it does
not install old software. Even with the same version label, modified engine,
module or locale content is rejected. Dependency or Python version differences
also fail before generation. Other environment differences that change output
are caught by the final checksum comparison; cross-platform byte identity is not
assumed.

Replay uses an isolated copy of the recorded optional-data cache, so ambient
`synthea fetch-data` downloads cannot silently change it. Original target/patch
paths can disappear after generation because their contents are archived. Engine
and locale resources must still be supplied by the matching installation.

The automatic manifest belongs to `Generator.run()` (including the CLI). Direct
calls to individual exporters do not have a complete generation recipe and do
not create one. Set `exporter.manifest.export=false` in a properties file to opt
out for runs that do not need this facility.

## Citation and optional DOI registration

`synthea cite manifest.json` prints the dataset ID, engine version, locale, seed,
generation date and population size. It does not contact a service.

```bash
synthea cite ./dataset/manifest.json --doi 10.1234/example
synthea cite ./dataset/manifest.json --register-doi my_repository
```

`--doi` adds an existing DOI to the citation. `--register-doi` explicitly invokes
one installed plugin from the `synthea.doi_registrars` entry-point group. These
options are mutually exclusive. No DOI service is bundled and registration never
runs during generation or regeneration.

A plugin declares an entry point such as:

```toml
[project.entry-points."synthea.doi_registrars"]
my_repository = "my_plugin:register_dataset"
```

`register_dataset(manifest: dict) -> str` receives the parsed manifest and returns
a DOI in `10.<registrant>/<suffix>` form. The plugin manages its own authentication,
publication policy and remote calls. The command prints the resulting citation;
it does not mutate the original manifest or upload dataset files itself.

Acceptance coverage lives in `tests/test_dataset_manifest.py`: exact round trips
for US/Spanish populations, FHIR/bulk/CSV/native JSON/reports, append runs,
downloaded data, ECG/DICOM companions and the genomics pack, plus incompatible
versions, corrupted inputs, output mismatches and disabled server side effects.
