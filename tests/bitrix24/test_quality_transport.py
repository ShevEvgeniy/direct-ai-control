import pytest

from packages.connectors.bitrix24.client import Client, APIError
from packages.connectors.bitrix24.config import Config
from packages.connectors.bitrix24.quality_transport import Reader


class Pages:
    def __init__(self, data):
        self.data, self.calls = iter(data), 0

    def call(self, method, params=None):
        self.calls += 1
        reply = next(self.data)
        if isinstance(reply, Exception):
            raise reply
        return reply


def test_dictionary_limit_is_independent_and_full():
    client = Pages([{'result': [{'ID': str(i)} for i in range(50)], 'total': 120, 'next': 50},
                    {'result': [{'ID': str(i)} for i in range(50, 100)], 'total': 120, 'next': 100},
                    {'result': [{'ID': str(i)} for i in range(100, 120)], 'total': 120}])
    rows, stats = Reader(client).read('crm.status.list', {}, 5000)
    assert len(rows) == stats['unique_records'] == stats['records_received'] == stats['api_total'] == 120
    assert stats['pages_loaded'] == 3 and stats['pagination_complete']


def test_truncated_page_and_duplicate_ids():
    client = Pages([{'result': [{'ID': '1'}, {'ID': '1'}, {'ID': '2'}, {'ID': '3'}], 'total': 4}])
    rows, stats = Reader(client).read('crm.lead.list', {}, 2)
    assert len(rows) == 2 and stats['records_received'] == 4
    assert stats['duplicate_ids'] == 1 and stats['truncated_by_limit']
    assert not stats['pagination_complete']


def test_repeated_page_cannot_loop():
    client = Pages([{'result': [{'ID': '1'}], 'next': 50}, {'result': [{'ID': '1'}], 'next': 100}])
    _, stats = Reader(client).read('crm.lead.list', {}, 100)
    assert stats['error'] == 'REPEATED_PAGE'


@pytest.mark.parametrize('limit_name,expected', [('max_pages', 'PAGE_BUDGET_EXCEEDED'),
                                               ('max_queries', 'QUERY_BUDGET_EXCEEDED')])
def test_bounded_queries(limit_name, expected):
    client = Pages([{'result': [{'ID': '1'}], 'next': 50}])
    _, stats = Reader(client, **{limit_name: 1}).read('crm.lead.list', {}, 100)
    assert client.calls == 1 and stats['error'] == expected


def test_total_mismatch_does_not_claim_complete():
    _, stats = Reader(Pages([{'result': [{'ID': '1'}], 'total': 4}])).read('crm.lead.list', {}, 100)
    assert stats['error'] == 'TOTAL_MISMATCH' and not stats['pagination_complete']


def test_remote_error_text_is_never_persisted():
    _, stats = Reader(Pages([APIError('SYNTHETIC_PRIVATE_TEXT')])).read('crm.lead.list', {}, 10)
    assert stats['error'] == 'API_ERROR'


def test_transport_budget_includes_retries():
    class Response:
        status_code = 429
        headers = {'Retry-After': '2'}
        def __enter__(self): return self
        def __exit__(self, *args): pass
    class Session:
        calls = 0
        def post(self, *args, **kwargs):
            self.calls += 1
            return Response()
    session, sleeps = Session(), []
    config = Config(webhook='https://bitrix.vztm.ru/rest/51/test/', enabled=True)
    client = Client(config, session, sleeps.append, max_requests=2)
    with pytest.raises(APIError, match='REQUEST_BUDGET_EXCEEDED'):
        client.call('scope')
    assert session.calls == client.requests_made == 2
    assert sleeps == [2, 2]


def test_new_endpoint_is_explicit_read_only_opt_in():
    config = Config()
    with pytest.raises(APIError, match='METHOD_FORBIDDEN'):
        Client(config).call('crm.category.list')
    assert 'crm.category.list' in Client(config, extra_read_methods=('crm.category.list',)).allowed_methods
    with pytest.raises(APIError, match='METHOD_FORBIDDEN'):
        Client(config, extra_read_methods=('crm.category.add',))


def test_non_paginated_category_response_uses_one_request():
    client = Pages([{'result': {'categories': [{'id': '0'}, {'id': '4'}]}, 'total': 2}])
    rows, stats = Reader(client).read('crm.category.list', {'entityTypeId': 2}, 5000,
                                    result_key='categories', id_field='id', paginated=False)
    assert len(rows) == 2 and stats['pages_loaded'] == 1 and stats['pagination_complete']
