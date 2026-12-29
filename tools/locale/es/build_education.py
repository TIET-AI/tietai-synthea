"""Highest level of education by sex and age from INE EPA table 6347, latest quarter.
usage: build_education.py <epa_6347.json> <outdir>
"""
import csv, json, re, sys
src, outdir = sys.argv[1:3]
LEVELS = {"Analfabetos": 0, "Estudios primarios incompletos": 0, "Educación primaria": 0,
          "Primera etapa de Educación Secundaria y similar": 0,
          "Segunda etapa de educación secundaria, con orientación general": 1,
          "Segunda etapa de educación secundaria con orientación profesional (incluye educación postsecundaria no superior)": 1,
          "Educación superior": 2}
counts, totals, periods = {}, {}, set()
for s in json.load(open(src, encoding="utf-8")):
    _, sex, ages, level = [p.strip() for p in s["Nombre"].split(". ")][:4]
    if sex == "Ambos sexos" or ages == "Total":
        continue
    bounds = [int(x) for x in re.findall(r"\d+", ages)]
    if bounds[0] < 25:
        continue
    latest = max(s["Data"], key=lambda x: x["Fecha"])
    periods.add((latest["Anyo"], latest["FK_Periodo"]))
    key = ({"Hombres": "M", "Mujeres": "F"}[sex], bounds[0], bounds[1] if len(bounds) > 1 else "")
    if level == "Total":
        totals[key] = latest["Valor"]
    else:
        counts.setdefault(key, [0, 0, 0])[LEVELS[level]] += latest["Valor"] or 0
assert len(periods) == 1, periods
rows = []
for key in sorted(counts, key=lambda k: (k[0], k[1])):
    assert abs(sum(counts[key]) - totals[key]) < 1, (key, counts[key], totals[key])
    rows.append([*key, *(round(v, 1) for v in counts[key])])
print("period", periods, "bands", len(rows),
      "higher 25+ %.3f" % (sum(r[5] for r in rows) / sum(sum(r[3:]) for r in rows)))
with open(f"{outdir}/education.csv", "w", newline="", encoding="utf-8") as fh:
    w = csv.writer(fh)
    w.writerow(["sex", "age_low", "age_high", "less_than_hs", "hs_degree", "higher"]); w.writerows(rows)
