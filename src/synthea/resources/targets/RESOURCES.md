# Population target provenance (30 November 2026)

Only small aggregate reference statistics are redistributed. Source percentages
are divided by 100, with no change to their population definition. Tolerances,
minimum sample sizes, code mappings and clinical-record proxies are authored
by PySynthea and must not be attributed to the statistical agencies. No patient
microdata are included. Source documents remain available without charge at
the linked agency websites. Use of these references does not imply endorsement
by CDC, HHS, the US Government, INE or the Ministerio de Sanidad.

## United States: `us.yml`

Source: CDC/NCHS. Federal statistical publications are public-domain material
under the [CDC agency-material policy](https://www.cdc.gov/other/agencymaterials.html).
Accessed 30 November 2026.

| Series | Reference and extraction |
|---|---|
| Diagnosed diabetes | [NCHS Data Brief 516](https://www.cdc.gov/nchs/products/databriefs/db516.htm), November 2024, Tables 1–2. NHANES August 2021–August 2023; crude adult 20+ prevalence 11.3%; ages 20–39: 2.2%, 40–59: 12.1%, 60+: 20.5%. Prior diagnosis excludes gestational diabetes. |
| Obesity | [NCHS Data Brief 508](https://www.cdc.gov/nchs/products/databriefs/db508.htm), September 2024, Table 1. NHANES August 2021–August 2023; BMI >=30 kg/m2. Crude ages 20–39: 35.5%, 40–59: 46.4%, 60+: 38.9%. |
| Prescription use | [NCHS Data Brief 334](https://www.cdc.gov/nchs/products/databriefs/db334.htm), May 2019, Figure 1. NHANES 2015–2016; use in the preceding 30 days. All ages: 45.8%, ages 0–11: 18.0%, 60+: 85.0%. |
| Mortality | [United States Life Tables, 2022, Table 1](https://ftp.cdc.gov/pub/Health_Statistics/NCHS/Publications/NVSR/74-02/Table01.xlsx). Central rates calculated as `dx/Lx`, using the spreadsheet's unrounded values, rather than its `qx` probability. Age 65: `1161.37060546875 / 81100.84375 = 0.014320080430343858`; age 75: `2030.3948974609375 / 65627.7265625 = 0.030938065415496426` deaths per person-year. |

The source measures are not calibrated simulation outcomes. Five percentage
points is the authored prevalence screening margin; mortality uses an absolute
0.02 deaths/person-year screening margin. Sparse mortality counts and small
age strata need substantially larger cohorts for meaningful inference.

## Spain: `../locale/es/targets.yml`

[INE EESE 2020 release](https://www.ine.es/prensa/eese_2020.pdf), published
26 April 2021, with [SNS methodology and detailed tables](https://www.sanidad.gob.es/estadEstudios/estadisticas/EncuestaEuropea/Enc_Eur_Salud_en_Esp_2020.htm).
Fieldwork July 2019–July 2020, residents aged 15+ in private households.
Accessed 30 November 2026. Licence and attribution follow the pack's existing
[INE CC BY 4.0 notice](../locale/es/RESOURCES.md) and
[INE legal notice](https://www.ine.es/aviso_legal/).

Elaboración propia con datos extraídos del sitio web del INE: www.ine.es.
Source last update: 26 April 2021. INE does not participate in, sponsor or
endorse this reuse.

- Page 2: doctor-diagnosed illness in the preceding 12 months, age 15+:
  hypertension 19.0%, diabetes 7.5%.
- Page 5: prescribed medication use in the preceding two weeks, age 15+:
  total 52.0%, men 46.2%, women 57.5%.
- Page 6: BMI >=30 kg/m2, age 18+: 16.0%. Survey height/weight are reported;
  the generator's recent clinical BMI is only a proxy.
- Daily smokers, age 15+: 19.8%. Accessed 29 December 2026.

Other Spanish references, accessed 29 December 2026:

- Homelessness: 86.6 per 100,000 inhabitants, people aged 18+ using shelters
  or canteens in municipalities over 20,000
  ([INE, Encuesta a las personas sin hogar 2022](https://www.ine.es/prensa/epsh_2022.pdf)).
- Problem drug use: 1.4% of people aged 15-64 score 4 or more on CAST, i.e.
  problem cannabis use
  ([EDADES 2024](https://pnsd.sanidad.gob.es/profesionales/sistemasInformacion/sistemaInformacion/pdf/2024_Informe_Ejecutivo_EDADES_es.pdf), section 2.6).
- Unwanted loneliness: 20% of people aged 18+
  ([Barómetro de la soledad no deseada 2024](https://www.soledades.es/estudios/barometro-soledad-no-deseada-espana-2024)).

The Spain pack's urban geographic subset differs from the national household
survey. The discrepancy is recorded as a limitation, not removed by widening
the target or claiming calibration.

## GBD/IHME

No GBD data are included. The [IHME free-of-charge non-commercial user
agreement](https://www.healthdata.org/sites/default/files/files/free-of-charge_non-commercial_user_agreement.pdf)
restricts commercial use and making the data available to commercial entities.
GBD reference coverage requires separately verified redistribution rights.
The loader supports a user-supplied licensed file without changing the engine.
