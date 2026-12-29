"""Build ``resources/medication_availability.csv`` from Drugs@FDA.

    python -I tools/medications/build_availability.py drugsatfda.zip

The archive is the FDA's public "Drugs@FDA data files" download
(https://www.fda.gov/drugs/drug-approvals-and-databases/drugsfda-data-files).

Each product ordered by a bundled module gets the date its newest ingredient
was first approved, in any salt or dose form. A combination may have been
approved later than its parts, so the date is a floor: a product is never
offered before it can have existed, but may be offered a little early.

Only ingredients first approved from 1981 on are written. The archive is
incomplete for older drugs and would date them by a late application.
"""

import csv
import io
import json
import re
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2] / 'src/synthea/resources'
FIRST_YEAR = '1981'

#: Products whose formulation, not ingredient, is what is new.
PRODUCT_DATES = {
    # Reformulated OxyContin, NDA 022272.
    '1049504': '2010-04-05', '1860154': '2010-04-05',
}

#: Old drugs that the archive only knows through a later application, or that
#: were sold in Europe long before their United States approval.
NOT_DATED = {
    'NITROGLYCERIN', 'LEVOTHYROXINE', 'MORPHINE', 'VASOPRESSIN', 'METHOTREXATE',
    'ALBUTEROL', 'VERAPAMIL', 'TRANEXAMIC', 'HYALURONIDASE', 'VANCOMYCIN',
    'INSULIN ISOPHANE', 'INSULIN HUMAN', 'INSULIN RECOMBINANT', 'ATENOLOL',
    'LABETALOL', 'PANCREATIN', 'CLINDAMYCIN',
}

#: First approvals missing from the archive.
INGREDIENT_DATES = {
    'INSULIN LISPRO': '1996-06-14',   # Humalog, NDA 020563, now a BLA
}


def rows(archive, name):
    with archive.open(name) as handle:
        text = io.TextIOWrapper(handle, encoding='latin-1')
        yield from csv.DictReader(text, delimiter='\t', quoting=csv.QUOTE_NONE)


def first_approvals(archive):
    """First approval per ingredient (salts kept) and per brand name."""
    applications = {}
    for row in rows(archive, 'Submissions.txt'):
        day = row['SubmissionStatusDate'][:10]
        if row['SubmissionType'] == 'ORIG' and row['SubmissionStatus'].strip() == 'AP' and day:
            number = row['ApplNo']
            applications[number] = min(day, applications.get(number, day))
    ingredients, brands = {}, {}
    for row in rows(archive, 'Products.txt'):
        day = applications.get(row['ApplNo'])
        if day is None:
            continue
        for name in row['ActiveIngredient'].upper().split(';'):
            name = name.strip()
            ingredients[name] = min(day, ingredients.get(name, day))
        brand = row['DrugName'].strip().upper()
        brands[brand] = min(day, brands.get(brand, day))
    return ingredients, brands


def ordered_products():
    products = {}
    for path in sorted((ROOT / 'modules').rglob('*.json')):
        for state in json.loads(path.read_text(encoding='utf-8'))['states'].values():
            if state['type'] == 'MedicationOrder':
                for code in state['codes']:
                    products.setdefault(str(code['code']), code['display'])
    return products


def ingredient_date(part, ingredients):
    """``(ingredient, date)`` for one component of a product name."""
    for name, day in INGREDIENT_DATES.items():
        if name in part:
            return name, day
    # Longest known ingredient named in the text, then every salt of its base.
    named = [n for n in ingredients
             if len(n) > 3 and re.search(rf'\b{re.escape(n)}\b', part)]
    if named:
        base = max(named, key=len)
    else:
        words = re.findall(r'[A-Z]{5,}', part)
        base = next((n for w in words for n in ingredients if n.startswith(w)), None)
        if base is None:
            return None
    if any(re.search(rf'\b{old}\b', base + ' ' + part) for old in NOT_DATED):
        return base, None
    stem = base.split(' ')[0]
    return base, min(day for n, day in ingredients.items() if n.split(' ')[0] == stem)


def product_date(code, display, ingredients, brands):
    if code in PRODUCT_DATES:
        return 'formulation', PRODUCT_DATES[code]
    text = re.sub(r'\[.*?\]', '', display.upper())
    dated = []
    for part in text.split(' / '):
        found = ingredient_date(part, ingredients)
        if found is None:
            # A branded pack ("Yaz 28 Day Pack") names no ingredient.
            brand = next((b for b in brands if len(b) > 2 and (
                part.strip() == b or part.strip().startswith(b + ' '))), None)
            if brand is None:
                return None
            found = brand, brands[brand]
        if found[1]:
            dated.append(found)
    if not dated:
        return None
    name, day = max(dated, key=lambda item: item[1])
    return name, day


def main():
    archive = zipfile.ZipFile(sys.argv[1])
    ingredients, brands = first_approvals(archive)
    written, undated = [], []
    for code, display in ordered_products().items():
        found = product_date(code, display, ingredients, brands)
        if found is None:
            undated.append(display)
        elif found[1][:4] >= FIRST_YEAR:
            written.append((found[1], found[0].title(), code, display))
    with open(ROOT / 'medication_availability.csv', 'w', newline='', encoding='utf-8') as handle:
        writer = csv.writer(handle, lineterminator='\n')
        writer.writerow(('code', 'available_from', 'limited_by', 'display'))
        for day, name, code, display in sorted(written):
            writer.writerow((code, day, name, display))
    print(f'{len(written)} products dated; no date for: ' + '; '.join(sorted(undated)))


if __name__ == '__main__':
    main()
