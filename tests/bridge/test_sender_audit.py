import pytest

from packages.bridge.sender_audit import (
    AuditError, exact_target, metrika_aggregate_guard, metrika_read_guard,
    read_offset_pages, read_time_pages, redact, retarget_arguments)


@pytest.mark.parametrize('method,path', [
    ('POST', '/management/v1/counter/64419943/goals'),
    ('POST', '/management/v1/counter/64419943/offline_conversions/upload'),
    ('DELETE', '/management/v1/counter/64419943/goals/1'),
    ('GET', '/management/v1/counter/123/goals'),
    ('GET', '/management/v1/counter/64419943/logrequests'),
])
def test_audit_rejects_writes_and_other_scopes(method, path):
    with pytest.raises(AuditError):
        metrika_read_guard(method, path)


def test_short_pages_do_not_prove_completion():
    calls = []
    def fetch(limit, offset):
        calls.append(offset)
        return {'uploadings': [{'id': offset + 1}] if offset < 3 else []}
    rows, coverage = read_offset_pages(fetch, key='uploadings')
    assert len(rows) == 3 and calls == [0, 1, 2, 3]
    assert coverage['complete'] and coverage['historical_retention'] == 'UNKNOWN'


def test_repeated_or_moving_page_is_partial():
    rows, coverage = read_offset_pages(lambda *_: {'u': [{'id': 1}]}, key='u')
    assert len(rows) == 1 and not coverage['complete']
    assert coverage['stop'] == 'DUPLICATE_OR_MOVING_CATALOGUE'


@pytest.mark.parametrize('payload', [{}, {'u': None}, {'u': [{'id': 'bad'}]}])
def test_invalid_page_not_empty_history(payload):
    _, coverage = read_offset_pages(lambda *_: payload, key='u')
    assert not coverage['complete']


def test_page_budget_is_not_complete_history():
    _, coverage = read_offset_pages(lambda _, offset: {'u': [{'id': offset}]},
                                    key='u', max_pages=2)
    assert not coverage['complete'] and coverage['stop'] == 'PAGE_BUDGET'


def test_exact_goal_and_safe_metadata():
    goal = {'type': 'action', 'conditions': [
        {'type': 'exact', 'url': 'mikizol_qualified_lead'}]}
    assert exact_target(goal)
    assert not exact_target(dict(goal, type='url'))
    assert not exact_target({'type': 'action', 'conditions': [
        {'type': 'contain', 'url': 'mikizol_qualified_lead'}]})
    text = redact('test@example.org +7 (999) 000-00-01')
    assert 'example.org' not in text and '999' not in text


def test_cdp_guard_only_allows_metadata_reads():
    path = '/cdp/api/v1/counter/64419943/last_uploadings'
    metrika_read_guard('GET', path)
    with pytest.raises(AuditError):
        metrika_read_guard('POST', path)
    with pytest.raises(AuditError):
        metrika_read_guard('GET', path.replace('64419943', '123'))


def test_cdp_timestamp_cursor_and_boundary_limitation():
    calls = []
    def fetch(limit, cursor):
        calls.append(cursor)
        return {'uploadings': [{'uploading_id': 'synthetic',
                                 'datetime': '2026-01-01 00:00:00'}] if cursor is None else []}
    rows, coverage = read_time_pages(fetch, limit=1)
    assert len(rows) == 1 and calls == [None, '2026-01-01 00:00:00']
    assert coverage['traversal_complete'] and coverage['boundary_ties_possible']


def test_cdp_ignored_cursor_is_not_complete():
    _, coverage = read_time_pages(lambda *_: {'uploadings': [
        {'uploading_id': 'synthetic', 'datetime': '2026-01-01 00:00:00'}]})
    assert not coverage['traversal_complete']


def test_cdp_invalid_response_not_an_empty_catalogue():
    _, coverage = read_time_pages(lambda *_: {'error': 'synthetic'})
    assert not coverage['traversal_complete'] and coverage['stop'] == 'INVALID_PAGE'


def test_aggregate_goal_counts_do_not_allow_visitor_dimensions():
    params = {'ids': '64419943', 'metrics': 'ym:s:goal123reaches'}
    metrika_aggregate_guard('GET', '/stat/v1/data', params)
    for extra in ({'dimensions': 'ym:s:clientID'}, {'filters': 'private'},
                  {'metrics': 'ym:s:visits'}, {'ids': '123'}):
        with pytest.raises(AuditError):
            metrika_aggregate_guard('GET', '/stat/v1/data', dict(params, **extra))


def test_failed_offset_read_retains_partial_coverage_without_remote_text():
    def fetch(limit, offset):
        if offset:
            raise RuntimeError('synthetic-private-response')
        return {'uploadings': [{'id': 1}]}
    rows, coverage = read_offset_pages(fetch, key='uploadings')
    assert len(rows) == coverage['records'] == 1 and not coverage['complete']
    assert coverage['stop'] == 'READ_FAILED'
    assert 'synthetic-private' not in str(coverage)


def test_failed_time_read_is_partial_without_remote_text():
    def fetch(*args):
        raise RuntimeError('synthetic-private-response')
    rows, coverage = read_time_pages(fetch)
    assert not rows and not coverage['traversal_complete']
    assert coverage['stop'] == 'READ_FAILED'
    assert 'synthetic-private' not in str(coverage)


def test_v5_retargeting_external_id_is_not_a_visitor_identifier():
    item = {'Rules': [{'Operator': 'ANY', 'Arguments': [
        {'ExternalId': 123, 'MembershipLifeSpan': 30}]}]}
    assert retarget_arguments(item) == [dict(external_id='123', rule_index=0,
                                            operator='ANY', membership_days=30)]


def test_unknown_retargeting_schema_is_not_no_goals():
    with pytest.raises(AuditError):
        retarget_arguments({'Rules': [{'Goals': []}]})
