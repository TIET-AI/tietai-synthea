"""Records that contradicted themselves in the Spain clinical review (#149)."""

import json
from collections import Counter
from datetime import datetime, timedelta

import pytest

from synthea import locale as locales
from synthea.engine.module import Module
from synthea.helpers.resources import resource_path
from synthea.world.health_record import Code, HealthRecord
from synthea.world.person import Person
from synthea.world.social import assign_background

NOW = datetime(2020, 1, 1)
SSRI = {'312938', '349332', '310385'}


def _person(seed=1, **attributes):
    person = Person(seed)
    person.attributes.update({'gender': 'F', 'birth_date': datetime(1970, 1, 1), **attributes})
    person.record = HealthRecord(person)
    return person


def _bundled(name):
    definition = json.loads(resource_path('modules', *(name + '.json').split('/'))
                            .read_text(encoding='utf-8'))
    return Module._create_from_json(name, definition)


def _order(state, at):
    module = Module._create_from_json('test_order', {'states': {
        'Initial': {'type': 'Initial', 'direct_transition': 'Order'},
        'Order': {'type': 'MedicationOrder', 'direct_transition': 'Terminal',
                  'codes': [{'system': 'RxNorm', 'code': '1', 'display': 'x'}], **state},
        'Terminal': {'type': 'Terminal'}}})
    person = _person()
    person.attributes['current_encounter'] = person.record.encounter_start(at, 'ambulatory')
    module.process(person, at)
    return person


@pytest.mark.parametrize('planned_end', [None, NOW + timedelta(days=30)])
def test_medicines_stop_at_death(planned_end):
    person = _person()
    finished = person.record.medication_start(NOW - timedelta(days=90), Code('RxNorm', '1', 'a'))
    finished.end_time = NOW - timedelta(days=60)
    open_course = person.record.medication_start(NOW - timedelta(days=9), Code('RxNorm', '2', 'b'))
    open_course.end_time = planned_end
    person.record.death(NOW)
    person.record.finalize(NOW + timedelta(days=7))

    assert open_course.end_time == NOW
    assert finished.end_time == NOW - timedelta(days=60)


def test_a_withdrawn_product_is_stopped_at_withdrawal():
    person = _order({'withdrawn': '1999-06-18'}, datetime(1990, 1, 1))
    assert person.record.medications[0].end_time == datetime(1999, 6, 18)


def test_a_withdrawn_product_is_not_ordered_afterwards():
    assert not _order({'withdrawn': '1999-06-18'}, datetime(1999, 6, 18)).record.medications


def test_an_early_planned_end_survives_a_later_withdrawal():
    person = _order({'withdrawn': '1999-06-18',
                     'prescription': {'duration': {'quantity': 5, 'unit': 'days'}}},
                    datetime(1990, 1, 1))
    assert person.record.medications[0].end_time == datetime(1990, 1, 6)


@pytest.mark.parametrize('order', [
    ('major_depressive_disorder', 'generalized_anxiety_disorder'),
    ('generalized_anxiety_disorder', 'major_depressive_disorder'),
])
def test_depression_and_anxiety_share_one_ssri(order):
    first_line = Counter()
    for seed in range(12):
        person = _person(seed)
        for name in order:
            module = _bundled(name)
            person.attributes[f'{name}_current_state'] = 'Diagnosis_Encounter'
            module.process(person, NOW)
        codes = [c.code for m in person.record.medications for c in m.codes]
        assert len(codes) == 1 and codes[0] in SSRI
        first_line[codes[0]] += 1
    assert len(first_line) > 1, "the first-line drug is not always the same one"


@pytest.mark.parametrize('diagnosed', [False, True])
def test_kidney_disease_is_diabetic_only_after_the_diagnosis(diagnosed):
    person = _person(ckd=2, nephropathy=True, microalbuminuria=True, proteinuria=True)
    person.record.encounter_start(NOW, 'wellness')
    if diagnosed:
        person.record.condition_start(NOW, Code('SNOMED-CT', '44054006', 'Diabetes'))
    _bundled('metabolic_syndrome/kidney_conditions').process(person, NOW)

    codes = {c.code for x in person.record.conditions for c in x.codes}
    assert '431856006' in codes  # CKD stage 2 is recorded either way
    assert ('127013003' in codes) is diagnosed


def _screen(person, name):
    """Run a screening many times, as at yearly check-ups."""
    module = _bundled(name)
    for year in range(40):
        at = NOW + timedelta(days=365 * year)
        person.attributes['current_encounter'] = person.record.encounter_start(at, 'wellness')
        person.attributes.pop(f'{name}_current_state', None)
        module.process(person, at)
    return {c.code for x in person.record.conditions for c in x.codes}


@pytest.mark.parametrize('exposed', [False, True])
def test_repeated_screening_does_not_create_social_findings(exposed):
    person = _person(partner_abuse_exposed=exposed, refugee_background=exposed)
    assert ('446654005' in _screen(person, 'encounter/sdoh_hrsn')) is exposed
    assert ('706893006' in _screen(person, 'encounter/hark_screening')) is exposed


def test_a_member_of_the_armed_forces_is_not_a_refugee():
    person = _person(refugee_background=True, veteran='gulf')
    assert '446654005' not in _screen(person, 'encounter/sdoh_hrsn')


def _backgrounds(pack, count=4000, **attributes):
    people = [_person(seed, **attributes) for seed in range(count)]
    for person in people:
        assign_background(person, pack)
    return people


def test_spanish_education_follows_the_age_band():
    pack = locales.get('es')

    def higher(age):
        people = _backgrounds(pack, age_at_creation=age)
        return sum(p.attributes['education'] == 'higher' for p in people) / len(people)

    # INE EPA 2023 Q4, women: 760.4 of 1275.3 at 25-29, 426.1 of 3914.3 at 70+.
    assert higher(27) == pytest.approx(0.596, abs=0.03)
    assert higher(80) == pytest.approx(0.109, abs=0.02)
    # Too young to have finished: the youngest settled band.
    assert higher(10) == pytest.approx(0.596, abs=0.03)


def test_background_rates_are_per_person_and_configurable():
    people = _backgrounds(locales.get('es'), foreign_national=True, age_at_creation=40,
                          **{'calibration.social.partner_abuse_women': 0.287})
    share = Counter(k for p in people for k in ('refugee_background', 'partner_abuse_exposed')
                    if p.attributes[k])
    assert share['refugee_background'] / len(people) == pytest.approx(0.05, abs=0.015)
    assert share['partner_abuse_exposed'] / len(people) == pytest.approx(0.287, abs=0.03)


def test_background_does_not_disturb_the_patients_generator():
    person, untouched = _person(5), _person(5)
    assign_background(person, locales.get('es'))
    assert person.random.random() == untouched.random.random()
