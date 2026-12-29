"""An EncounterEnd closes its own module's visit, never another's (#142).

``current_encounter`` is shared by every module. A state catching up after a
Delay runs at the Delay's expiry, so it could close a visit another module had
opened later, giving an encounter that ended before it started.
"""

from datetime import datetime, timedelta

from synthea.engine.module import Module
from synthea.world.health_record import HealthRecord
from synthea.world.person import Person

STEP = timedelta(days=7)
START = datetime(2020, 1, 1)


def _module(name, states):
    return Module._create_from_json(name, {'states': {
        'Initial': {'type': 'Initial', 'direct_transition': next(iter(states))},
        **states,
        'Terminal': {'type': 'Terminal'},
    }})


def _visit(days, end_to='Terminal'):
    """Open a visit, wait, close it."""
    return {
        'Visit': {'type': 'Encounter', 'encounter_class': 'ambulatory',
                  'direct_transition': 'Stay'},
        'Stay': {'type': 'Delay', 'exact': {'quantity': days, 'unit': 'days'},
                 'direct_transition': 'End'},
        'End': {'type': 'EncounterEnd', 'direct_transition': end_to},
    }


def _person():
    person = Person()
    if getattr(person, 'record', None) is None:
        person.record = HealthRecord(person)
    return person


def test_catching_up_does_not_end_a_later_visit_of_another_module():
    first = _module('test_first', _visit(3))
    second = _module('test_second', _visit(2))
    person = _person()

    first.process(person, START)
    # The second module opens its visit in the next step, before the first
    # catches up to the end of its own, three days after START.
    second.process(person, START + STEP)
    first.process(person, START + STEP)
    second.process(person, START + 2 * STEP)

    mine, other = person.record.encounters
    assert (mine.time, mine.end_time) == (START, START + timedelta(days=3))
    assert (other.time, other.end_time) == (
        START + STEP, START + STEP + timedelta(days=2))


def test_ending_a_visit_leaves_the_other_one_current():
    first = _module('test_first', _visit(3))
    second = _module('test_second', _visit(30))
    person = _person()

    first.process(person, START)
    second.process(person, START + STEP)
    first.process(person, START + STEP)

    assert person.attributes['current_encounter'] is person.record.encounters[1]
    assert person.record.encounters[1].end_time is None


def test_an_end_state_without_a_visit_of_its_own_ends_nothing():
    owner = _module('test_owner', _visit(30))
    stray = _module('test_stray', {
        'End': {'type': 'EncounterEnd', 'direct_transition': 'Terminal'}})
    person = _person()

    owner.process(person, START)
    stray.process(person, START)

    assert person.record.encounters[0].end_time is None


def test_a_caller_ends_the_visit_its_submodule_opened(monkeypatch):
    inner = _module('test_sub/open', {
        'Visit': {'type': 'Encounter', 'encounter_class': 'inpatient',
                  'direct_transition': 'Terminal'}})
    monkeypatch.setitem(Module._modules, inner.name, inner)
    caller = _module('test_caller', {
        'Call': {'type': 'CallSubmodule', 'submodule': inner.name,
                 'direct_transition': 'End'},
        'End': {'type': 'EncounterEnd', 'direct_transition': 'Terminal'}})
    person = _person()

    caller.process(person, START)

    assert person.record.encounters[0].end_time == START


def test_a_submodule_ends_the_visit_its_caller_opened(monkeypatch):
    inner = _module('test_sub/close', {
        'End': {'type': 'EncounterEnd', 'direct_transition': 'Terminal'}})
    monkeypatch.setitem(Module._modules, inner.name, inner)
    caller = _module('test_caller', {
        'Visit': {'type': 'Encounter', 'encounter_class': 'inpatient',
                  'direct_transition': 'Call'},
        'Call': {'type': 'CallSubmodule', 'submodule': inner.name,
                 'direct_transition': 'Terminal'}})
    person = _person()

    caller.process(person, START)

    assert person.record.encounters[0].end_time == START
