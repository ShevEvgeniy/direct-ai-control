import hashlib
import json
import sqlite3

import pytest

from packages.bridge.config import Settings, ensure_local_config, read_env
from packages.bridge.core import BridgeError


@pytest.fixture
def defaults():
    return dict(BRIDGE_MODE='DRY_RUN', BRIDGE_ENABLED='true', BRIDGE_UPLOAD_ENABLED='false',
        BRIDGE_MAIN_COUNTER='123', BRIDGE_CONTROL_COUNTER='456', BRIDGE_MAIN_SITE='example.org',
        BRIDGE_PORTAL='crm.example.org', BRIDGE_TARGET='mikizol_qualified_lead',
        BRIDGE_TIMEZONE='Europe/Moscow', BRIDGE_INTERVAL_MINUTES='60',
        BRIDGE_LOOKBACK_HOURS='48', BRIDGE_MAX_VISIT_AGE_DAYS='20',
        BRIDGE_MIK_CATEGORY_IDS='19,20', BRIDGE_DEMO_CATEGORY_IDS='27',
        BRIDGE_MIK_UTM_SOURCES='sample-mik', BRIDGE_EXCLUDED_UTM_SOURCES='sample-other')


def test_config_key_created_once_never_in_repr(tmp_path, defaults):
    path=tmp_path/'bridge.env';directory=tmp_path/'journals'
    assert ensure_local_config(path, defaults, directory)
    before=path.read_bytes()
    assert not ensure_local_config(path, defaults, directory)
    assert path.read_bytes()==before
    settings=Settings.load(path,{})
    key=read_env(path)['BRIDGE_HMAC_HEX']
    assert len(key)==64
    assert key not in repr(settings)
    assert key not in json.dumps(settings.summary())


@pytest.mark.parametrize('journal_bytes', [b'journal', b''])
def test_missing_key_existing_journal_does_not_generate(tmp_path, defaults, journal_bytes):
    path=tmp_path/'bridge.env';directory=tmp_path/'journals';directory.mkdir()
    (directory/'old.sqlite').write_bytes(journal_bytes)
    with pytest.raises(BridgeError,match='HMAC_MISSING'):
        ensure_local_config(path,defaults,directory)
    assert not path.exists()


@pytest.mark.parametrize('field,value', [('BRIDGE_MODE','LIVE'),('BRIDGE_UPLOAD_ENABLED','true'),
    ('BRIDGE_ENABLED','false'),('BRIDGE_MAIN_COUNTER','456'),('BRIDGE_TIMEZONE','UTC'),
    ('BRIDGE_TARGET','other_goal'),('BRIDGE_MAX_VISIT_AGE_DAYS','21'),
    ('BRIDGE_MIK_CATEGORY_IDS','0,10'),('BRIDGE_HMAC_HEX','invalid')])
def test_unsafe_config_rejected_without_rewriting(tmp_path,defaults,field,value):
    path=tmp_path/'bridge.env'
    ensure_local_config(path,defaults,tmp_path/'journals')
    original=hashlib.sha256(path.read_bytes()).digest()
    with pytest.raises(BridgeError,match='INVALID_PRIVATE_CONFIGURATION'):
        Settings.load(path,{field:value})
    assert hashlib.sha256(path.read_bytes()).digest()==original


def test_existing_blank_key_is_not_replaced(tmp_path, defaults):
    path=tmp_path/'bridge.env';path.write_text('BRIDGE_HMAC_HEX=\n')
    with pytest.raises(BridgeError,match='INVALID_HMAC'):
        ensure_local_config(path,defaults,tmp_path/'journal')
    assert path.read_text()=='BRIDGE_HMAC_HEX=\n'


def test_concurrent_initialization_cannot_append_another_key(tmp_path, defaults):
    path = tmp_path / 'bridge.env'
    path.write_text('BRIDGE_MODE=DRY_RUN\n')
    lock = tmp_path / 'bridge.env.init-lock'
    lock.write_text('')
    with pytest.raises(BridgeError, match='CONFIG_INITIALIZATION_IN_PROGRESS'):
        ensure_local_config(path, defaults, tmp_path / 'journal')
    assert path.read_text() == 'BRIDGE_MODE=DRY_RUN\n'
    assert lock.exists()
