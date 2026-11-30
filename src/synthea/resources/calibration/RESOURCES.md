# Calibration reference provenance

The target files use the `tietai.population-targets/v1` schema and retain their
measurement definitions, limitations and authored screening tolerances. No
fitted overlay is enabled by default.

- Adult diabetes and US BMI references are copied from the CDC/NHANES targets
  documented in [the population reference provenance](../targets/RESOURCES.md).
- `us-targets.yml` adds diagnosed hypertension, 27.6% among adults age 18+ in
  2023: [NHIS Early Release, Table 1 and footnote 4](https://www.cdc.gov/nchs/data/nhis/earlyrelease/earlyrelease202405.pdf).
  The source includes reported hypertension/high blood pressure or prescribed
  medication for hypertension in the preceding year. A recorded diagnosis is
  an explicit proxy. This is an early-release annual estimate before final
  editing/weighting, not measured hypertension from NHANES.
- COPD at ages 45–54 is 2.9% in 2023: [NCHS Data Brief 529, Figure 1 data table](https://www.cdc.gov/nchs/products/databriefs/db529.htm).
  Its notes explicitly identify age-specific estimates as not age adjusted.
  The 3.8% age-adjusted all-adult estimate is not compared to a crude cohort.
- Spanish BMI uses the existing INE/SNS EESE 2020 reference, retaining its
  CC BY 4.0 attribution and self-reported-height/weight limitation documented
  in [the reference provenance](../targets/RESOURCES.md).

CDC/NCHS figures are US federal government statistics in the public domain;
see [CDC materials policy](https://www.cdc.gov/other/agencymaterials.html).
Sources accessed 30 November 2026. GBD/IHME data remain excluded.

`*-bmi-targets.yml` explicitly measures simulated current BMI within seven
days. It does not change the original clinical-observation reference files,
impute missing observations, or assert equivalence to survey measurements.

Parameter metadata and search bounds are authored PySynthea engineering
controls (Apache-2.0). They expose existing model probabilities/distributions
and adult weight trajectories. They are not clinical effect-size estimates.
