"""Social background that belongs to a person rather than to a visit.

The screening modules ask the same questions at every check-up. Drawing the
answer each time made a lifetime finding more likely the more often a patient
was seen: at 5% per screening, half of all adults became refugees (#149).
These facts are drawn once, at birth, and the modules read them.

They come from a generator of their own, derived from the patient's seed, so
adding or changing one does not disturb any other draw.
"""

import csv
import random
from functools import lru_cache
from typing import TYPE_CHECKING, Optional, Tuple

from synthea.helpers.rng import derive_seed
from synthea.world.calibration import calibration

if TYPE_CHECKING:  # pragma: no cover - typing only
    from synthea.world.person import Person

#: Values of the ``education`` attribute, as the screening module and notes
#: read them. Anything other than the first two is higher education.
EDUCATION_LEVELS = ('less_than_hs', 'hs_degree', 'higher')

#: Attainment is not settled before this age, so younger patients (who are
#: only ever screened as adults) are given the shares of this band.
SETTLED_AGE = 25


@lru_cache(maxsize=None)
def _education_rows(path: str) -> Tuple[tuple, ...]:
    with open(path, newline='', encoding='utf-8') as handle:
        return tuple(
            (row['sex'], int(row['age_low']),
             int(row['age_high']) if row['age_high'] else None,
             tuple(float(row[level]) for level in EDUCATION_LEVELS))
            for row in csv.DictReader(handle))


def _education(person: 'Person', pack, rand: random.Random) -> Optional[str]:
    path = pack.data_path(getattr(pack, 'education_file', None))
    if path is None:
        return None
    # The age at the reference date, not at death: the bands describe cohorts.
    age = max(SETTLED_AGE, person.attributes.get('age_at_creation') or 0)
    sex = 'M' if person.attributes.get('gender') == 'M' else 'F'
    for row_sex, low, high, counts in _education_rows(str(path)):
        if row_sex == sex and low <= age and (high is None or age < high + 1):
            return rand.choices(EDUCATION_LEVELS, weights=counts)[0]
    return None


def assign_background(person: 'Person', pack) -> None:
    """Draw education, refugee background and exposure to partner abuse."""
    rand = random.Random(derive_seed(person.seed, 0, 'social'))
    education, refugee, abuse = (random.Random(rand.getrandbits(64))
                                 for _ in range(3))

    level = _education(person, pack, education)
    if level is not None:
        person.attributes['education'] = level

    # A pack that knows nationality sets `foreign_national`.
    rate = (calibration(person, 'social.refugee_foreign', 0.05)
            if person.attributes.get('foreign_national')
            else calibration(person, 'social.refugee_native', 0.00011))
    person.attributes['refugee_background'] = refugee.random() < rate

    rate = (calibration(person, 'social.partner_abuse_men', 0.442)
            if person.attributes.get('gender') == 'M'
            else calibration(person, 'social.partner_abuse_women', 0.473))
    person.attributes['partner_abuse_exposed'] = abuse.random() < rate
