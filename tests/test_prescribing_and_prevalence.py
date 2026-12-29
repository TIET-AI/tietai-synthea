"""Products on the market, contraindications and lifetime rates (#149)."""

import json
import re
from collections import Counter
from datetime import datetime, timedelta

import pytest
import yaml

from synthea import locale as locales
from synthea.engine.logic import Logic
from synthea.engine.module import Module
from synthea.engine.transition import Transition
from synthea.export.plausibility import binomial_tail, load_rules, validate_directory
from synthea.export.targets import TargetError, load_reference, measure
from synthea.helpers.resources import resource_path
from synthea.modules.core.lifecycle import LifecycleModule
from synthea.world import prescribing
from synthea.world.health_record import Code, HealthRecord
from synthea.world.person import Person
from synthea.world.social import assign_background

NOW = datetime(2020, 1, 1)
NAPROXEN, PARACETAMOL, WARFARIN, TACROLIMUS = '198014', '313782', '855332', '1664463'
HEART_FAILURE, CKD3 = '88805009', '433144002'


def _person(seed=1, **attributes):
    person = Person(seed)
    person.attributes.update({'gender': 'F', 'birth_date': datetime(1970, 1, 1), **attributes})
    person.record = HealthRecord(person)
    return person


def _run(person, states, at=NOW):
    module = Module._create_from_json('test', {'states': {
        'Initial': {'type': 'Initial', 'direct_transition': next(iter(states))},
        **states, 'Terminal': {'type': 'Terminal'}}})
    person.attributes['current_encounter'] = person.record.encounter_start(at, 'ambulatory')
    module.process(person, at)
    return person


def _order(code, **more):
    return {'type': 'MedicationOrder', 'direct_transition': 'Terminal',
            'codes': [{'system': 'RxNorm', 'code': code, 'display': 'x'}], **more}


def _onset(code):
    return {'type': 'ConditionOnset', 'direct_transition': 'Terminal',
            'codes': [{'system': 'SNOMED-CT', 'code': code, 'display': 'x'}]}


def _module(name):
    return json.loads(resource_path('modules', *(name + '.json').split('/'))
                      .read_text(encoding='utf-8'))['states']


# -- products on the market --------------------------------------------------

@pytest.mark.parametrize('display,first_year', [
    ('ledipasvir', 2014), ('Abuse-Deterrent', 2010), ('topiramate', 1996),
    ('sumatriptan', 1992), ('Clavulanate', 1984), ('adalimumab', 2002),
    ('Sertraline', 1991), ('escitalopram', 2002), ('FLUoxetine 20', 1987)])
def test_products_named_in_the_review_have_their_first_year(display, first_year):
    codes = {str(c['code']) for path in resource_path('modules').rglob('*.json')
             for s in json.loads(path.read_text(encoding='utf-8'))['states'].values()
             if s['type'] == 'MedicationOrder' for c in s['codes'] if display in c['display']}
    assert codes
    assert {prescribing.availability()[c].year for c in codes} == {first_year}


def test_a_product_is_not_ordered_before_it_is_on_the_market():
    first = prescribing.availability()['1591943']
    before = _run(_person(), {'Order': _order('1591943')}, first - timedelta(days=1))
    assert not before.record.medications
    assert _run(_person(), {'Order': _order('1591943')}, first).record.medications


def test_a_product_without_a_date_is_always_available():
    assert prescribing.is_available('not-a-product', datetime(1900, 1, 1))


def test_no_oxycodone_reformulation_before_it_existed():
    options = _module('opioid_addiction')['Pain_Vital_2']['conditional_transition']
    assert options[0]['condition']['year'] == 2011
    assert options[0]['transition'] == 'Directed_Use_Prescription3'


# -- contraindications -------------------------------------------------------

@pytest.mark.parametrize('first', [_onset(HEART_FAILURE), _order(WARFARIN), _order(TACROLIMUS)])
def test_an_nsaid_is_replaced_when_contraindicated(first):
    person = _run(_person(), {
        'First': {**first, 'direct_transition': 'Order'}, 'Order': _order(NAPROXEN)})
    codes = [m.codes[0].code for m in person.record.medications]
    assert NAPROXEN not in codes and PARACETAMOL in codes


@pytest.mark.parametrize('then', [_onset(HEART_FAILURE), _order(WARFARIN)])
def test_a_running_nsaid_stops_when_it_becomes_contraindicated(then):
    person = _run(_person(), {
        'Order': _order(NAPROXEN, direct_transition='Then'), 'Then': then})
    nsaid = next(m for m in person.record.medications if m.codes[0].code == NAPROXEN)
    assert nsaid.end_time == NOW


def test_an_nsaid_is_kept_with_an_unrelated_or_resolved_condition():
    person = _run(_person(), {
        'First': {**_onset(CKD3), 'direct_transition': 'Order'}, 'Order': _order(NAPROXEN)})
    assert [m.codes[0].code for m in person.record.medications] == [NAPROXEN]

    person = _person()
    past = person.record.condition_start(NOW - timedelta(days=90), Code('SNOMED-CT', HEART_FAILURE, 'x'))
    person.record.condition_end(past, NOW - timedelta(days=30))
    _run(person, {'Order': _order(NAPROXEN)})
    assert person.record.medications[0].codes[0].code == NAPROXEN


def test_a_single_dose_of_tacrolimus_does_not_stop_later_nsaids():
    person = _run(_person(), {
        'Dose': _order(TACROLIMUS, administration=True, direct_transition='Order'),
        'Order': _order(NAPROXEN)})
    assert person.record.medications[-1].codes[0].code == NAPROXEN


def test_every_bundled_nsaid_is_listed_and_the_validator_agrees():
    nsaid = prescribing.contraindications()[0]
    ordered = {str(c['code']) for path in resource_path('modules').rglob('*.json')
               for s in json.loads(path.read_text(encoding='utf-8'))['states'].values()
               if s['type'] == 'MedicationOrder' and not s.get('administration')
               for c in s['codes']
               if re.search('naproxen|ibuprofen|diclofenac|ketorolac|meloxicam|celecoxib|indomet',
                            c['display'], re.I)}
    assert ordered == set(nsaid['medications'])
    rule = next(r for r in load_rules(locales.get('us'))[0] if r['id'] == 'nsaid-contraindicated')
    assert set(rule['codes']) == set(nsaid['medications'])
    assert set(rule['other_codes']) == set(nsaid['conditions'])
    assert set(rule['with_medications']) == set(nsaid['with_medications'])


# -- coronary revascularisation ----------------------------------------------

def _heart_patient(**calibration):
    return _person(**{f'calibration.cardiovascular.{k}': v for k, v in calibration.items()})


@pytest.mark.parametrize('cabg_share,year,expected', [
    (0.0, 2015, 'PCI_Admission'), (1.0, 2015, 'CABG'), (0.0, 1975, 'CABG'), (1.0, 1960, 'Terminal')])
def test_revascularisation_follows_its_period_and_share(cabg_share, year, expected):
    person = _heart_patient(cabg_share=cabg_share)
    assert _follow('stable_ischemic_heart_disease', 'Revascularisation', person,
                   datetime(year, 1, 1)) == expected


@pytest.mark.parametrize('share,expected', [(0.0, 'Terminal'), (1.0, 'Revascularisation')])
def test_only_a_share_of_persisting_angina_is_revascularised(share, expected):
    person = _heart_patient(stable_revascularisation=share)
    assert _follow('stable_ischemic_heart_disease', 'Symptoms_Continue', person) == expected


@pytest.mark.parametrize('share,expected', [(0.0, 'Cardiology'), (1.0, 'Cardiac_Surgery')])
def test_the_nstemi_pathway_uses_the_same_bypass_share(share, expected):
    person = _heart_patient(cabg_share=share)
    assert _follow('heart/nsteacs_pathway', 'Initial_Revasc_Strategy', person) == expected


def test_a_stent_is_placed_during_an_admission_of_one_day():
    states = _module('stable_ischemic_heart_disease')
    states['Initial'] = {'type': 'Initial', 'direct_transition': 'PCI_Admission'}
    module, person = Module._create_from_json('ihd', {'states': states}), _person()
    for day in range(3):
        module.process(person, NOW + timedelta(days=day))
    visit = person.record.encounters[-1]
    assert visit.end_time == NOW + timedelta(days=1)
    assert [p.codes[0].code for p in person.record.procedures] == ['33367005', '415070008']


# -- lifetime findings -------------------------------------------------------

def _population(code, n=3000):
    pack = locales.get(code)
    people = []
    for seed in range(n):
        person = _person(seed, **{k: v for k, v in (pack.calibration or {}).items()})
        assign_background(person, pack)
        people.append(person.attributes)
    return people


def test_background_shares_follow_the_calibration():
    people = _population('es')
    share = lambda key, value=True: sum(p[key] == value for p in people) / len(people)
    assert share('criminal_background') == pytest.approx(0.03, abs=0.01)
    assert share('opioid_misuse_susceptible') == pytest.approx(0.5, abs=0.03)
    assert share('social_contact_married', 'isolated') == pytest.approx(0.065, abs=0.015)
    assert share('social_contact_unmarried', 'isolated') == pytest.approx(0.165, abs=0.02)
    assert share('social_contact_unmarried', 'limited') == pytest.approx(0.165, abs=0.02)
    assert share('social_contact_unmarried', 'regular') == pytest.approx(0.335, abs=0.03)


@pytest.mark.parametrize('status,question', [('M', 'Q16M'), ('S', 'Q16O')])
def test_marital_status_is_read_by_its_code(status, question):
    person = _person(marital_status={'code': status, 'display': 'x'})
    option = _module('encounter/sdoh_hrsn')['Q16']['conditional_transition'][0]
    assert Logic.test(option['condition'], person, NOW) is (question == 'Q16M')


def _follow(module, state, person, at=NOW):
    return Transition.create_transition(_module(module)[state]).follow(person, at)


def test_screening_answers_do_not_change_between_visits():
    person = _person(criminal_background=False, social_contact_unmarried='isolated')
    answers = Counter(_follow('encounter/sdoh_hrsn', 'Q18', person) for _ in range(2000))
    assert 'A18_Yes' not in answers
    answers = Counter(_follow('encounter/sdoh_hrsn', 'Q16O', person) for _ in range(2000))
    assert set(answers) == {'A16_LessThanOne', 'A16_NotAnswer'}
    person.attributes['criminal_background'] = True
    assert _follow('encounter/sdoh_hrsn', 'Q18', person) == 'A18_Yes'


def test_low_income_does_not_get_the_opioid_rate_of_ptsd():
    person = _person(3, socioeconomic_status='Low')
    low = Counter(_follow('opioid_addiction', 'General_Population', person) for _ in range(4000))
    assert low['Enter_Directed_Use'] < 10
    person.attributes['ptsd'] = True
    ptsd = Counter(_follow('opioid_addiction', 'General_Population', person) for _ in range(4000))
    assert 35 < ptsd['Enter_Directed_Use'] < 100


@pytest.mark.parametrize('susceptible,age,expected', [
    (True, 30, 'Misuse'), (False, 30, 'Reset_Opioid_var_Towards_Gen_Pop'),
    (True, 17, 'Reset_Opioid_var_Towards_Gen_Pop')])
def test_misuse_needs_susceptibility_and_adulthood(susceptible, age, expected):
    person = _person(opioid_misuse_susceptible=susceptible, birth_date=datetime(2020 - age, 1, 1))
    assert _follow('opioid_addiction', 'Misuse_Check', person) == expected


def test_children_do_not_become_homeless_on_their_own():
    states = _module('homelessness')
    assert states['Initial']['direct_transition'] == 'Adult'
    child = _person(birth_date=datetime(2010, 1, 1))
    assert not Logic.test(states['Adult']['allow'], child, NOW)
    assert Logic.test(states['Adult']['allow'], _person(), NOW)


def test_homelessness_rates_are_calibrated():
    person = _person(socioeconomic_status='Low', **{'calibration.social.homelessness_onset_low_income': 1.0})
    assert _follow('homelessness', 'Potential_Homelessness', person) == 'Begin_Homelessness'
    person = _person(homelessness_category='temporary', **{'calibration.social.homelessness_exit_temporary': 0.0})
    assert 'End_Homelessness' not in {_follow('homelessness', 'Living_Homeless', person) for _ in range(500)}


def test_spanish_smoking_reaches_the_survey_share():
    """One in five aged 15 and over smokes daily (EESE 2020)."""
    module, smokers, adults = LifecycleModule(), 0, 1500
    for seed in range(adults):
        # Ages 16-80, evenly: enough to see the balance of starting and quitting.
        years = seed % 65
        person = _person(seed, birth_date=datetime(2004 - years, 1, 1),
                         **locales.get('es').calibration)
        start = datetime(2020 - years, 1, 2)
        for week in range(years * 52 + 1):
            module._smoking(person, start + timedelta(weeks=week))
            if person.attributes['smoker'] is False:
                break
        smokers += person.attributes['smoker']
    assert smokers / adults == pytest.approx(0.198, abs=0.05)


# -- prevalence rules --------------------------------------------------------

def _cohort(tmp_path, smokers, total, homeless=0):
    root = tmp_path / 'run'
    root.mkdir()
    entries = []
    for i in range(total):
        ref = {'reference': f'Patient/p{i}'}
        entries += [
            {'resourceType': 'Patient', 'id': f'p{i}', 'birthDate': '1980-01-01'},
            {'resourceType': 'Encounter', 'id': f'e{i}', 'subject': ref,
             'period': {'start': '2020-01-01T10:00:00Z', 'end': '2020-01-01T11:00:00Z'}},
            {'resourceType': 'Observation', 'id': f'o{i}', 'subject': ref,
             'effectiveDateTime': '2020-01-01T10:00:00Z',
             'code': {'coding': [{'system': 'http://loinc.org', 'code': '72166-2'}]},
             'valueCodeableConcept': {'coding': [{
                 'system': 'http://snomed.info/sct',
                 'code': '449868002' if i < smokers else '266919005'}]}}]
        if i < homeless:
            entries.append({
                'resourceType': 'Condition', 'id': f'c{i}', 'subject': ref,
                'onsetDateTime': '2019-01-01T10:00:00Z',
                'code': {'coding': [{'system': 'http://snomed.info/sct', 'code': '32911000'}]}})
    (root / 'x.json').write_text(json.dumps({
        'resourceType': 'Bundle', 'type': 'collection', 'entry': [
            {'fullUrl': f"https://example.test/fhir/{r['resourceType']}/{r['id']}", 'resource': r}
            for r in entries]}), encoding='utf-8')
    return validate_directory(root, locale='es')


def _prevalence(report):
    return [f['message'].split(':')[0] for f in report['findings']
            if f['rule'] == 'es-population-prevalence']


@pytest.mark.parametrize('smokers,homeless,expected', [
    (20, 1, ['es-social-isolation']),
    (0, 0, ['es-daily-smoking', 'es-social-isolation']),
    (60, 0, ['es-daily-smoking', 'es-social-isolation']),
    (20, 7, ['es-homelessness', 'es-social-isolation'])])
def test_prevalence_is_compared_with_the_locale_reference(tmp_path, smokers, homeless, expected):
    report = _cohort(tmp_path, smokers, 100, homeless)
    assert _prevalence(report) == expected
    assert report['errors'] == 0


def test_a_small_cohort_is_not_judged(tmp_path):
    report = _cohort(tmp_path, 0, 20)
    assert _prevalence(report) == []
    rule = next(r for r in report['rules'] if r['id'] == 'es-population-prevalence')
    assert (rule['checked'], rule['skipped']) == (0, 4)


def test_binomial_tail_matches_exact_values():
    assert binomial_tail(2, 2, 0.5, True) == pytest.approx(0.25)
    assert binomial_tail(1, 2, 0.5, False) == pytest.approx(0.75)
    assert binomial_tail(0, 50, 0.1, False) == pytest.approx(0.9 ** 50)


def _smoking_target():
    pack = locales.get('es')
    document, _ = load_reference(pack.data_path(pack.targets_file))
    return next(t for t in document['targets'] if t['id'] == 'es-daily-smoking')


def test_coded_answers_are_measured_from_the_latest_one():
    person, target = _person(), _smoking_target()
    assert measure(person, NOW, target) == {'value': None}
    for days, code in ((400, '449868002'), (10, '8517006')):
        observation = person.record.observation(
            NOW - timedelta(days=days), Code('LOINC', '72166-2', 'x'),
            Code('SNOMED-CT', code, 'x'))
        assert observation.value.code == code
    assert measure(person, NOW, target) == {'value': 0}
    assert measure(person, NOW - timedelta(days=100), target) == {'value': 1}


def test_value_codes_only_apply_to_an_observation_share(tmp_path):
    target = dict(_smoking_target(), metric='condition_prevalence')
    path = tmp_path / 'targets.yml'
    path.write_text(yaml.safe_dump({'schema': 'tietai.population-targets/v1', 'version': '1',
                                    'locale': 'es', 'targets': [target]}), encoding='utf-8')
    with pytest.raises(TargetError, match='value_codes'):
        load_reference(path)
