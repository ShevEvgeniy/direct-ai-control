from packages.connectors.bitrix24.quality_history import analyze_history

LEAD = {'DATE_CREATE': '2026-11-17T00:00:00+03:00'}


def event(index, status, hour, kind=2):
    return {'ID': str(index), 'STATUS_ID': status, 'TYPE_ID': kind,
            'CREATED_TIME': f'2026-11-17T{hour:02d}:00:00+03:00'}


def test_first_target_reentry_and_safe_sequences():
    rows = [event(1, 'NEW', 0, 1), event(2, 'Q', 1), event(3, 'NEW', 2), event(4, 'Q', 3)]
    result = analyze_history([(LEAD, rows, {'pagination_complete': True})], ('Q',), population=1, mode='full')
    assert result['first_target_with_complete_history'] == 1
    assert result['seconds_to_first_target']['median'] == 3600
    assert result['repeated_target_entry_leads'] == 1
    assert result['sequence_counts'] == {'NEW -> Q -> NEW -> Q': 1}
    assert result['complete_for_cohort']


def test_missing_and_partial_history_do_not_prove_first_confirmation():
    result = analyze_history([(LEAD, [], {'pagination_complete': True}),
        (LEAD, [event(3, 'Q', 3)], {'pagination_complete': False})], ('Q',), population=3)
    assert result['missing_history'] == 1 and result['incomplete_history'] == 2
    assert result['first_target_observed'] == 1 and result['first_target_with_complete_history'] == 0
    assert result['unchecked_leads'] == 1 and not result['complete_for_cohort']


def test_target_status_is_never_inferred():
    result = analyze_history([(LEAD, [event(1, 'Q', 0, 1)], {'pagination_complete': True})], population=1)
    assert result['target_analysis'] == 'UNCONFIGURED' and result['first_target_observed'] == 0


def test_redundant_consecutive_status_is_not_reentry():
    result = analyze_history([(LEAD, [event(1, 'Q', 0, 1), event(2, 'Q', 1)],
                               {'pagination_complete': True})], ('Q',), population=1)
    assert result['repeated_target_entry_leads'] == 0


def test_current_status_mismatch_is_not_complete_history():
    lead = dict(LEAD, STATUS_ID='Q')
    result = analyze_history([(lead, [event(1, 'NEW', 0, 1)], {'pagination_complete': True})], population=1)
    assert result['current_status_mismatches'] == 1 and not result['complete_for_cohort']
