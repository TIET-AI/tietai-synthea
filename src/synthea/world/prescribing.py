"""What may be prescribed: products on the market, and contraindications.

Two tables decide it, so modules do not each repeat the checks (#149):

- ``medication_availability.csv``: the date each product could first be
  prescribed (built by ``tools/medications/build_availability.py``);
- ``medication_contraindications.yml``: medicines that must not be taken with
  a condition or another medicine, and what is given instead.
"""

import csv
from datetime import datetime
from functools import lru_cache
from typing import TYPE_CHECKING, Dict, Optional, Tuple

import yaml

from synthea.helpers.resources import resource_path

if TYPE_CHECKING:  # pragma: no cover - typing only
    from synthea.world.health_record import HealthRecord


@lru_cache(maxsize=None)
def availability() -> Dict[str, datetime]:
    """First date each product can be ordered, by RxNorm code."""
    path = resource_path('medication_availability.csv')
    with open(path, newline='', encoding='utf-8') as handle:
        return {row['code']: datetime.fromisoformat(row['available_from'])
                for row in csv.DictReader(handle)}


@lru_cache(maxsize=None)
def contraindications() -> Tuple[dict, ...]:
    text = resource_path('medication_contraindications.yml').read_text(encoding='utf-8')
    return tuple(yaml.safe_load(text)['contraindications'])


def is_available(code: str, time: datetime) -> bool:
    first = availability().get(str(code))
    return first is None or time >= first


def contraindicated(record: 'HealthRecord', code: str, time: datetime) -> Optional[dict]:
    """The rule that forbids this medicine for this patient now, if any."""
    for rule in contraindications():
        if str(code) in rule['medications'] and (
                any(record.has_active_condition_code(c) for c in rule['conditions'])
                or any(record.is_taking(c, time) for c in rule['with_medications'])):
            return rule
    return None


def stop_contraindicated(record: 'HealthRecord', code: str, time: datetime) -> None:
    """End the medicines that a condition or medicine just started forbids."""
    for rule in contraindications():
        if str(code) in rule['conditions'] or str(code) in rule['with_medications']:
            for medicine in rule['medications']:
                record.stop_taking(medicine, time)
