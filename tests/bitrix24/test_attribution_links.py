import json
import pytest

from packages.connectors.bitrix24.client import APIError, Client
from packages.connectors.bitrix24.config import Config
from packages.connectors.bitrix24.link_diagnostics import id_filter, control_links, summarize_links
from packages.connectors.bitrix24.quality_period import Period
from packages.connectors.bitrix24.quality_transport import Reader

PERIOD = Period.build('2025-04-01', '2025-04-28')
REFERENCE = '801234567'


def test_documented_id_filter_has_integer_array_and_no_date_filter():
    params = id_filter(['123', 456])
    assert params == {'@ID': [123, 456]}
    assert json.loads(json.dumps(params))['@ID'] == [123, 456]
    assert not any('DATE' in key for key in params)


@pytest.mark.parametrize('values', [[], ['0'], ['not-an-id'], list(range(1, 52))])
def test_id_batches_are_validated(values):
    with pytest.raises(Exception, match='INVALID_ID_BATCH'):
        id_filter(values)


class LinkCRM:
    def __init__(self, scalar=None, grouped=None):
        self.scalar, self.grouped, self.calls = scalar, grouped or [], []
    def call(self, method, params=None):
        self.calls.append((method, params))
        if method == 'crm.lead.list':
            assert params['filter'] == {'@ID': [int(REFERENCE)]}
            assert set(params['select']) == {'ID', 'DATE_CREATE', 'SOURCE_ID'}
            return {'result': self.grouped, 'total': len(self.grouped)}
        assert params == {'id': int(REFERENCE)}
        if isinstance(self.scalar, Exception): raise self.scalar
        return {'result': self.scalar}


def test_empty_group_then_scalar_found_is_filter_mismatch_not_deleted():
    row = {'ID': REFERENCE, 'DATE_CREATE': '2025-03-01T00:00:00+03:00', 'SOURCE_ID': 'SYN_SOURCE',
           'NAME': 'SYN_PERSON_PRIVATE', 'EMAIL': 'private@example.invalid'}
    crm = LinkCRM(scalar=row)
    resolved, result = control_links(Reader(crm), [REFERENCE], PERIOD, 1)
    assert len(crm.calls) == 2 and result['states']['FILTER_MISMATCH'] == 1
    assert resolved == [{key: row[key] for key in ('ID', 'DATE_CREATE', 'SOURCE_ID')}]
    output = json.dumps(result)
    assert REFERENCE not in output and row['NAME'] not in output
    assert not result['empty_group_proves_deletion']


@pytest.mark.parametrize('error,state', [('ACCESS_DENIED', 'ACCESS_DENIED'), ('NOT_FOUND', 'NOT_FOUND'),
                                       ('HTTP_404', 'NOT_FOUND'), ('NETWORK_ERROR', 'LINK_UNRESOLVED')])
def test_control_reports_safe_error_states(error, state):
    _, result = control_links(Reader(LinkCRM(scalar=APIError(error))), [REFERENCE], PERIOD, 1)
    assert result['states'][state] == 1


def test_shared_query_budget_stops_scalar_control():
    crm = LinkCRM(scalar={'ID': REFERENCE})
    _, result = control_links(Reader(crm, max_queries=1), [REFERENCE], PERIOD, 1)
    assert len(crm.calls) == 1 and result['errors'] == {'QUERY_BUDGET_EXCEEDED': 1}


def test_unresolved_deals_and_unique_references_are_distinct():
    deals = [{'LEAD_ID': REFERENCE}, {'LEAD_ID': REFERENCE}, {'LEAD_ID': ''}]
    result = summarize_links(deals, [], PERIOD)
    assert result['unresolved_deals'] == 2 and result['unresolved_unique_lead_references'] == 1
    assert result['deals_by_state']['NO_LEAD_ID'] == 1


def test_requests_json_serializer_keeps_array_structure():
    class Response:
        status_code = 200
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def iter_content(self, size): yield b'{"result": []}'
    class Session:
        def post(self, url, **kwargs):
            assert kwargs['json']['filter'] == {'@ID': [123, 456]}
            assert kwargs['allow_redirects'] is False
            return Response()
    client = Client(Config(webhook='https://bitrix.vztm.ru/rest/51/test/', enabled=True), Session())
    client.call('crm.lead.list', {'filter': id_filter(['123', '456'])})
