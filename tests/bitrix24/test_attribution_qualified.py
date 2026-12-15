import json

from packages.connectors.bitrix24.attribution_classification import AttributionOptions, classify
from packages.connectors.bitrix24.attribution_identifiers import identifier_states
from packages.connectors.bitrix24.attribution_qualified import analyze_qualified, qualification_events, match_candidates, quantile
from packages.connectors.bitrix24.quality_identifiers import CLIENT
from packages.connectors.bitrix24.quality_period import Period

PERIOD = Period.build('2025-04-01', '2025-04-28')


def event(index, status, hour):
    return {'ID': str(index), 'TYPE_ID': '1' if index == 1 else '2', 'STATUS_ID': status,
            'CREATED_TIME': f'2025-04-02T{hour:02d}:00:00+03:00'}


def test_conversion_reentry_exit_and_first_confirmation_delay():
    lead = {'ID': '101', 'DATE_CREATE': '2025-04-02T00:00:00+03:00', 'STATUS_ID': 'SYN_EXIT', CLIENT: '123456789012345678'}
    history = [event(1, 'NEW', 0), event(2, 'CONVERTED', 1), event(3, 'SYN_EXIT', 2),
               event(4, 'CONVERTED', 3), event(5, 'SYN_EXIT', 4)]
    result, _ = analyze_qualified([lead], [(lead, history, {'pagination_complete': True})],
        identifier_states([lead]), [classify(lead, AttributionOptions())], [], PERIOD, AttributionOptions())
    assert result['current_converted'] == 0 and result['ever_reached_observed'] == 1
    assert result['repeat_entries_observed'] == 1 and result['subsequent_exits_observed'] == 2
    assert result['confirmation_delay']['median_seconds'] == 3600
    assert result['cohort_by_first_confirmation']['population_complete'] is False
    assert lead[CLIENT] not in json.dumps(result)


def test_incomplete_or_missing_history_cannot_prove_first_achievement():
    lead = {'ID': '101', 'DATE_CREATE': '2025-04-02T00:00:00+03:00', 'STATUS_ID': 'CONVERTED'}
    result = qualification_events(lead, [event(2, 'CONVERTED', 1)], {'pagination_complete': False}, 'CONVERTED')
    assert result['first_observed'] is not None and result['first_confirmed'] is None
    assert qualification_events(lead, [], {'pagination_complete': True}, 'CONVERTED')['missing']


def test_quantiles_and_current_snapshot_are_separate():
    assert quantile([3600, 7200, 10800, 14400], .5) == 9000
    assert quantile([3600, 7200, 10800, 14400], .75) == 11700
    assert quantile([3600, 7200, 10800, 14400], .9) == 13320
    assert quantile([], .9) is None


def test_matching_interface_is_memory_only_and_requires_confirmed_business():
    lead = {'ID': '101', 'DATE_CREATE': '2025-04-02T00:00:00+03:00', 'STATUS_ID': 'CONVERTED',
            CLIENT: '123456789012345678', 'UF_CRM_SYN_BUSINESS': 'SYN_A'}
    options = AttributionOptions(business_mapping={'rules': [{'dimension': 'business_direction', 'value': 'MIKIZOL',
        'evidence_kind': 'SPECIALIZED_FIELD', 'confirmed': True,
        'conditions': [{'field': 'UF_CRM_SYN_BUSINESS', 'value': 'SYN_A'}]}],
        'counter_hints': {'MIKIZOL': {'counter': 'SYN_COUNTER_PRIVATE'}}})
    states = identifier_states([lead])
    classification = [classify(lead, options)]
    _, events = analyze_qualified([lead], [(lead, [event(1, 'NEW', 0), event(2, 'CONVERTED', 1)],
        {'pagination_complete': True})], states, classification, [], PERIOD, options)
    candidates = list(match_candidates([lead], states, classification, events, options))
    assert len(candidates) == 1 and candidates[0].visitor_identifier == lead[CLIENT]
    assert lead[CLIENT] not in repr(candidates[0]) and 'SYN_COUNTER_PRIVATE' not in repr(candidates[0])
    assert candidates[0].validity == 'UNKNOWN'
    assert not list(match_candidates([lead], states, [classify({}, AttributionOptions())], events, options))


def test_converted_lead_and_multiple_deals_remain_one_candidate_not_a_sale():
    lead = {'ID': '101', 'DATE_CREATE': '2025-04-02T00:00:00+03:00', 'STATUS_ID': 'CONVERTED'}
    result, _ = analyze_qualified([lead], [], identifier_states([lead]), [classify(lead, AttributionOptions())],
        [{'LEAD_ID': '101'}, {'LEAD_ID': '101'}], PERIOD, AttributionOptions(), links_complete=True)
    assert result['current_converted'] == 1
    assert result['current_linked_deals']['observed_deals'] == 2
    assert result['history_unchecked'] == 1 and result['confirmation_delay']['median_seconds'] is None
    assert 'NOT_A_SALE' in result['definition']


def test_creation_and_first_confirmation_date_cohorts_are_distinct():
    lead = {'ID': '101', 'DATE_CREATE': '2025-04-02T00:00:00+03:00', 'STATUS_ID': 'CONVERTED'}
    later = dict(event(2, 'CONVERTED', 1), CREATED_TIME='2025-05-01T00:00:00+03:00')
    result, _ = analyze_qualified([lead], [(lead, [event(1, 'NEW', 0), later], {'pagination_complete': True})],
        identifier_states([lead]), [classify(lead, AttributionOptions())], [], PERIOD, AttributionOptions())
    assert result['cohort_by_creation']['records'] == 1
    assert result['cohort_by_first_confirmation']['records_observed'] == 0
