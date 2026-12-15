import json
import sqlite3
import pytest
from packages.connectors.bitrix24.config import Config, initialize
from packages.connectors.bitrix24.diagnostics import analyze, collect, save

def test_fill_and_comments():
    fields = {'UF_CRM_LEAD_YM_UID': {'title': 'ym_uid', 'isReadOnly': False, 'isImmutable': False},
              'UTM_SOURCE': {'title': 'UTM'}}
    rows = [{'ID': '1', 'UF_CRM_LEAD_YM_UID': '12345678', 'COMMENTS': 'ym_uid=87654321'},
            {'ID': '2', 'COMMENTS': 'ym_uid=12345678 yclid=123456789', 'UTM_SOURCE': 'test'}]
    result = analyze(rows, fields)
    assert result['metrics']['ym_uid']['percent'] == 50
    assert result['metrics']['ym_uid_comments_only']['count'] == 1
    assert result['metrics']['conflicting_identifiers']['count'] == 1
    assert result['fields'][0]['potentially_writable']
    assert result['fields'][0]['write_permission'] == 'UNVERIFIED'
    assert '87654321' not in json.dumps(result)

def test_unobserved_field_has_unknown_fill():
    result = analyze([{'ID': '1'}], {'NOT_SELECTED': {'title': 'not selected'}})
    assert result['fields'][0]['in_sample'] is False
    assert result['fields'][0]['filled_percent'] is None

def test_observed_empty_field_has_zero_fill():
    result = analyze([{'ID': '1', 'EMPTY': ''}], {'EMPTY': {'title': 'empty'}})
    assert result['fields'][0]['filled_percent'] == 0

def test_waiting_reports_idempotent(tmp_path):
    result = collect(Config())
    assert result['status'] == 'WAITING_FOR_CREDENTIALS'
    save(result, tmp_path)
    save(result, tmp_path)
    assert len(list((tmp_path / 'reports').glob('*'))) == 3
    with sqlite3.connect(tmp_path / 'database/diagnostics.db') as db:
        assert db.execute('SELECT count(*) FROM runs').fetchone()[0] == 1
    report = (tmp_path / 'reports/ACC-003.1-report.md').read_text(encoding='utf-8')
    assert report.count('\n## ') == 12
    env = tmp_path / 'config/.env'
    env.write_text('keep me')
    initialize(tmp_path)
    assert env.read_text() == 'keep me'

def test_disabled_never_connects():
    class NoNetwork:
        def call(self, *args):
            raise AssertionError('network forbidden')
    assert collect(Config(webhook='https://bitrix.vztm.ru/rest/51/test/'), NoNetwork())['status'] == 'DISABLED'

@pytest.mark.parametrize('profile_denied,complete,expected', [
    (True, True, 'PARTIAL'), (False, True, 'COMPLETED'), (False, False, 'PARTIAL')])
def test_full_discovery_and_independent_failure(tmp_path, profile_denied, complete, expected):
    from packages.connectors.bitrix24.client import ALLOWED, APIError
    class Synthetic:
        def call(self, method, params=None):
            if method == 'profile' and profile_denied:
                raise APIError('ACCESS_DENIED')
            if method.endswith('.fields'):
                return {'result': {key: {'title': key} for key in
                                   ('ID', 'SOURCE_ID', 'STATUS_ID', 'LEAD_ID')}}
            return {'result': {}}
        def pages(self, method, params=None, result_key=None):
            self.last_page = {'complete': complete, 'total': 2, 'count': 2}
            if method == 'crm.status.list':
                return iter([{'ENTITY_ID': 'SOURCE', 'STATUS_ID': 'EMAIL', 'NAME': 'E-mail'},
                             {'ENTITY_ID': 'STATUS', 'STATUS_ID': 'NEW', 'NAME': 'Не обработан'}])
            if method == 'crm.lead.list':
                return iter([{'ID': '1', 'SOURCE_ID': 'EMAIL', 'STATUS_ID': 'NEW'},
                             {'ID': '2', 'SOURCE_ID': 'EMAIL', 'STATUS_ID': 'NEW'}])
            if method == 'crm.stagehistory.list':
                assert params['entityTypeId'] == 1 and result_key == 'items'
            return iter([])
    result = collect(Config(webhook='https://bitrix.vztm.ru/rest/51/test/', enabled=True), Synthetic())
    assert result['status'] == expected
    assert set(result['methods']) == ALLOWED
    assert result['methods']['crm.deal.list']['status'] == 'AVAILABLE'
    assert result['channels']['EMAIL']['classification'] == 'email'
    assert result['requested_stages']['Не обработан'] == ['NEW']
    save(result, tmp_path)
    saved = json.loads((tmp_path / 'reports/ACC-003.1-summary.json').read_text(encoding='utf-8'))
    assert saved['status'] == expected
    if profile_denied:
        assert saved['methods']['profile']['reason'] == 'ACCESS_DENIED'

def test_run_without_credentials_stays_in_temp(tmp_path):
    from packages.connectors.bitrix24.diagnostics import run
    assert run(tmp_path) == 'WAITING_FOR_CREDENTIALS'
    assert (tmp_path / 'database/diagnostics.db').exists()

def test_invalid_config_stays_in_temp(tmp_path):
    from packages.connectors.bitrix24.diagnostics import run
    initialize(tmp_path)
    (tmp_path / 'config/.env').write_text('BITRIX24_READ_ONLY=false', encoding='utf-8')
    assert run(tmp_path) == 'INVALID_CONFIG'

def test_isolation_blocks_network_and_production():
    from pathlib import Path
    import socket
    import requests
    with pytest.raises(AssertionError, match='HTTP'):
        requests.get('https://example.invalid')
    with pytest.raises(AssertionError, match='HTTP'):
        socket.create_connection(('example.invalid', 443))
    with pytest.raises(AssertionError, match='Production storage'):
        Path('C:/DirectAI_Data/config/.env').open()
    with pytest.raises(AssertionError, match='SQLite'):
        sqlite3.connect('C:/DirectAI_Data/database/diagnostics.db')
