import json
import pytest
import requests
from packages.connectors.bitrix24.client import Client, APIError
from packages.connectors.bitrix24.config import Config, ConfigError, load_config

URL = 'https://bitrix.vztm.ru/rest/51/synthetic_secret/'

class Response:
    def __init__(self, data=None, status=200):
        self.data, self.status_code = data, status
    def __enter__(self):
        return self
    def __exit__(self, *args):
        pass
    def iter_content(self, size):
        yield json.dumps(self.data).encode()

class Session:
    def __init__(self, replies):
        self.replies, self.calls = iter(replies), []
    def post(self, *args, **kwargs):
        self.calls.append(kwargs)
        reply = next(self.replies)
        if isinstance(reply, Exception):
            raise reply
        return reply

def make(replies, **kwargs):
    session = Session(replies)
    return Client(Config(webhook=URL, enabled=True, **kwargs), session, lambda _: None), session

@pytest.mark.parametrize('url', ['http://bitrix.vztm.ru/rest/51/x/', 'https://evil.test/rest/51/x/',
                                     'https://bitrix.vztm.ru@evil.test/rest/51/x/', URL + '?secret=x'])
def test_invalid_webhook(url):
    with pytest.raises(ConfigError) as exc:
        Config(webhook=url)
    assert url not in str(exc.value)

@pytest.mark.parametrize('method', ['crm.lead.add', 'crm.lead.update', 'crm.lead.delete',
                                         'crm.lead.convert', 'batch', 'crm.lead.list/../update'])
def test_forbidden(method):
    client, session = make([])
    with pytest.raises(APIError, match='METHOD_FORBIDDEN'):
        client.call(method)
    assert not session.calls

def test_config(tmp_path):
    assert not load_config(tmp_path / 'missing', {}).enabled
    path = tmp_path / '.env'
    path.write_text('BITRIX24_MAX_RECORDS=10\nBITRIX24_ENABLED=false')
    assert load_config(path, {'BITRIX24_ENABLED': 'true'}).enabled
    with pytest.raises(ConfigError):
        load_config(path, {'BITRIX24_READ_ONLY': 'false'})

def test_retries_and_no_redirects():
    client, session = make([Response(status=429), Response(status=503), Response({'result': []})])
    assert client.call('scope')['result'] == []
    assert len(session.calls) == 3
    assert all(c['allow_redirects'] is False and c['timeout'] == 30 for c in session.calls)

@pytest.mark.parametrize('reply, code', [(Response(status=302), 'HTTP_302'),
    (Response({'error': 'ACCESS_DENIED', 'error_description': URL}), 'ACCESS_DENIED'),
    (Response({'error': URL}), 'REST_ERROR'), (Response([]), 'INVALID_RESPONSE'),
    (requests.ConnectionError(URL), 'NETWORK_ERROR')])
def test_errors_are_safe(reply, code):
    client, _ = make([reply], retries=0)
    with pytest.raises(APIError) as exc:
        client.call('profile')
    assert str(exc.value) == code
    assert 'synthetic_secret' not in repr(client.config)

def test_pages_and_limit():
    client, _ = make([Response({'result': [{'ID': '1'}], 'next': 50, 'total': 3}),
                     Response({'result': [{'ID': '2'}, {'ID': '3'}]})], max_records=2)
    assert len(list(client.pages('crm.lead.list'))) == 2
    assert not client.last_page['complete']

def test_repeated_page():
    page = {'result': [{'ID': '1'}], 'next': 50}
    client, _ = make([Response(page), Response(page)])
    with pytest.raises(APIError, match='REPEATED_PAGE'):
        list(client.pages('crm.lead.list'))

def test_rest_rate_limit_retry():
    client, session = make([Response({'error': 'QUERY_LIMIT_EXCEEDED'}), Response({'result': []})])
    assert client.call('scope')['result'] == []
    assert len(session.calls) == 2

@pytest.mark.parametrize('page', [
    {'result': [], 'next': 50}, {'result': [{'ID': '1'}], 'next': 0},
    {'result': [{'ID': '1'}], 'next': '50'}])
def test_invalid_cursor(page):
    client, _ = make([Response(page)])
    with pytest.raises(APIError, match='INVALID_CURSOR'):
        list(client.pages('crm.lead.list'))

def test_oversized_response_is_rejected():
    client, _ = make([Response({'result': 'x' * (4 * 1024 * 1024)})])
    with pytest.raises(APIError, match='RESPONSE_BUDGET_EXCEEDED'):
        client.call('profile')

def test_invalid_json_is_sanitized():
    class InvalidJSON(Response):
        def iter_content(self, size):
            yield b'invalid json containing only synthetic content'
    client, _ = make([InvalidJSON()])
    with pytest.raises(APIError, match='^INVALID_JSON$'):
        client.call('profile')
