# Population quality and calibration

`synthea calibrate` fits declared module parameters to versioned population
references, then checks the chosen parameters on a different seed. It writes a
parameter overlay and a convergence report; it never edits source modules,
reference values, tolerances, minimum samples or coverage requirements.

```sh
synthea calibrate --targets src/synthea/resources/calibration/us-targets.yml \
  --modules hypertension,diabetes,copd \
  --parameters hypertension.risk_scale,metabolic_syndrome_disease.risk_scale,copd.incidence_scale \
  -p 600 --validation-population 1200 --evaluations 40 \
  -s 56 --validation-seed 1056 -r 20230101 --threads 2 -o calibration/us

synthea -p 1000 -s 57 -r 20230101 \
  --calibration-overlay calibration/us/overlay.yml -o output/calibrated
```

Resource paths above are relative to a checkout. In an installed distribution,
locate them with `synthea.helpers.resources.resource_path`. `diabetes` is a
calibration CLI alias for `metabolic_syndrome_disease` and
`metabolic_syndrome_care`. Core modules remain enabled unless explicitly
disabled in a properties file. `--modules` defines the simulation context;
`--parameters` selects which declarations to tune. A later run with more disease
modules is a different context and needs its own validation.

The optional US calibration references cover diagnosed adult diabetes,
diagnosed hypertension in the preceding year, and COPD at ages 45–54. Sources
and proxy limitations accompany each target. The COPD estimate is age-specific,
not the age-adjusted all-adult rate. These references do not alter the normal
locale target list. Small cohorts may contain too few living adults in that
age band; calibration then returns `insufficient_data`.

## Recorded BMI and current simulated BMI

The default report still measures BMI recorded in the preceding year. Routine
visits are spaced two to three years apart for many adults, so missing recent
measurements are expected even when physiological BMI is current. Missing
values are not zeros; no extra visits or observations are created for fitting.

`physiology_targets` is a separate, informational diagnostic using current
simulated BMI updated within seven days. It retains the original source values
and limitations. It never changes `targets_passed` or the outcome of an explicit
recorded-observation gate. The measurement basis is explicit in every row.

For BMI fitting, use `calibration/us-bmi-targets.yml` or
`calibration/es-bmi-targets.yml` with `--modules lifecycle`. Available parameters
control adult weight, adult gain and geriatric loss. Defaults remain unchanged;
bounds define a search space, not evidence of clinical validity. Child growth
is unaffected by these adult parameters.
The adult weight multiplier phases in over ages 20–25 to avoid a birthday jump.

Mortality rows expose events, person-years and insufficiency reasons. Increase
the cohort to obtain enough observations in a narrow age band; the calibrator
cannot manufacture exposure or make an insufficient target pass.

## Parameter declarations and overlays

JSON modules declare a `calibration.parameters` object:

```json
{
  "calibration": {
    "parameters": {
      "risk": {
        "mode": "set",
        "paths": ["/states/Initial/distributed_transition/0/distribution"],
        "bounds": [0.01, 0.8],
        "initial": 0.1,
        "description": "Probability of the selected branch"
      }
    }
  }
}
```

`set` replaces numeric fields; `scale` multiplies original values. Paths use
JSON Pointer escaping. Several paths can share a parameter to preserve group
ratios. Bounds, finite values, path existence and transition probability mass
are checked before simulation. The last GMF branch keeps its remainder
semantics. Overlapping parameter paths are rejected. Core declarations live
in `calibration/core.json` and address explicit `calibration.*` settings.

An overlay identifies its locale, version, named values and exact module-file
hashes. Changed modules, wrong locales and unknown/out-of-bounds parameters are
rejected. `--initial-overlay` can start from deliberately perturbed values.
Source files stay intact; subsequent ordinary runs return to their defaults.

Locale packs can declare `calibration_overlay_file` relative to their resource
root. An explicit `--calibration-overlay` or `generate.calibration.overlay`
overrides it. Overlay values take precedence over matching scalar settings.
State replacement patches cannot be combined with an overlay. Dataset
manifests archive overlays and custom modules for replay without the originals.

## Search, validation and interpretation

The search uses a Gaussian-process surrogate and expected improvement, with
periodic exploitation and a seeded initial design. This follows the Bayesian
optimization approach described by [Snoek, Larochelle and Adams (2012)](https://papers.nips.cc/paper_files/paper/2012/hash/05311655a15b75fab86956663e1819cd-Abstract.html).
The objective is mean squared discrepancy normalized by each target's authored
tolerance. Every candidate uses the same population seed. The optimizer aims
inside half the tolerance before stopping early; acceptance tolerances are
unchanged. Its surrogate is not a clinical model or a parameter posterior.

The validation seed is distinct and unseen during search. Reports include
per-target before/after and validation outcomes, parameter history, coverage,
sample sizes, hashes, dependency versions and the simulation recipe.
`converged` requires every fitting and validation target to pass. Budget
exhaustion or validation misses return `not_converged` with a candidate overlay
and a nonzero exit. Insufficient data and simulation errors also fail; module
exceptions cannot silently become successful evaluations.

The same inputs, seed and pinned environment reproduce the overlay. Worker
counts preserve patient-index aggregation order. Targets may be insensitive to
some parameters or compatible with many values. Recovery tests establish that
the tool can recover known synthetic parameters, not that fitted epidemiologic
parameters are identifiable or that generated records are representative.

A fit applies only to its selected targets, population, date and module context.
Clinical plausibility, unselected metrics, larger independent cohorts and
downstream use still need evaluation. Candidate overlays are not installed as
locale defaults automatically.
