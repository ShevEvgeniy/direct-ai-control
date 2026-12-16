import io
import json
import sqlite3
from unittest.mock import patch

import pytest

from packages.bridge import core
from packages.bridge.__main__ import json_rows
from packages.bridge.adapter import from_crm, tick
from packages.bridge.sources import canonical_request_key
from packages.bridge.dry_run import mock_replay, journal_summary

NOW = core.timestamp('2026-12-16T10:00:00Z')
START = '2026-12-01T00:00:00Z'


@pytest.fixture
def row():
    return dict(request_key='lead:7', business='MIKIZOL', confidence='CONFIRMED',
                history_complete=True, status='CONVERTED', entries=1, no_reversal=True,
                client_id='1234567890123456789', visit_client_id='1234567890123456789',
                counter='123', unambiguous_visit=True, visit='2026-12-12T09:00:00Z',
                created='2026-12-12T10:00:00Z', first='2026-12-12T10:01:00Z',
                **{key: True for key in core.BUSINESS_RULES})


def execute(path, rows, **kwargs):
    options = dict(secret=b'x'*32, portal='synthetic.invalid', counter='123',
                   start=START, now=NOW, namespace='MOCK')
    options.update(kwargs)
    return core.run(rows, path, **options)


def test_equivalent_timestamp_is_same_payload(tmp_path, row):
    path = tmp_path/'journal.sqlite'
    assert execute(path, [row])['counts'] == {'SIMULATED': 1}
    equivalent = dict(row, first='2026-12-12T13:01:00+03:00')
    assert execute(path, [equivalent])['counts'] == {'ALREADY_SIMULATED': 1}


def test_audit_records_actual_replay_outcome(tmp_path, row):
    path = tmp_path / 'journal.sqlite'
    execute(path, [row])
    execute(path, [row])
    with sqlite3.connect(path) as con:
        assert con.execute('SELECT decision FROM dry_audit ORDER BY run_id').fetchall() == [
            ('SIMULATED',), ('ALREADY_SIMULATED',)]
        assert con.execute('SELECT decision FROM dry_decisions').fetchone()[0] == 'ALREADY_SIMULATED'


@pytest.mark.parametrize('field,value', [('entries', True), ('entries', '1'),
    ('history_complete', 1), ('commercial', 1), ('manager_confirmed', 'true'),
    ('unique_request', None), ('sender_exclusive', None), ('never_sent', None)])
def test_non_boolean_proof_or_bad_count_never_ready(tmp_path, row, field, value):
    result = execute(tmp_path/'journal.sqlite', [dict(row, **{field:value})])
    assert 'SIMULATED' not in result['counts']


def test_distinct_requests_same_client_and_lead_deal_alias(tmp_path, row):
    assert canonical_request_key('lead', '7') == canonical_request_key('deal', '8', '7')
    second = dict(row, request_key=canonical_request_key('lead', '9'))
    assert execute(tmp_path/'journal.sqlite', [row, second])['counts'] == {'SIMULATED': 2}


def test_cancelled_qualification_holds_existing_event(tmp_path, row):
    path = tmp_path/'journal.sqlite'
    execute(path, [row])
    result = execute(path, [dict(row, status='JUNK', no_reversal=False)])
    assert result['counts'] == {'REVIEW_HISTORY': 1}
    assert journal_summary(path)['states'] == {'REVIEW_REQUIRED': 1}
    assert execute(path, [row])['counts'] == {'HELD': 1}


def test_changed_client_is_held_not_reserved_again(tmp_path, row):
    path = tmp_path/'journal.sqlite'
    execute(path, [row])
    changed = dict(row, client_id='1234567890123456788', visit_client_id='1234567890123456788')
    assert execute(path, [changed])['counts'] == {'CHANGED': 1}
    assert journal_summary(path)['events'] == 1


def test_missing_history_exit_is_unknown(row):
    result = from_crm(dict(STATUS_ID='CONVERTED'), {'business_direction': {
        'value':'MIKIZOL','confidence':'CONFIRMED'}}, {'complete':True}, {}, {})
    assert result['no_reversal'] is None


@pytest.mark.parametrize('namespace', ['HISTORICAL','LIVE_DRY_RUN'])
def test_journal_namespace_cannot_be_reused(tmp_path, row, namespace):
    path = tmp_path/'journal.sqlite'
    execute(path, [row])
    with pytest.raises(core.BridgeError, match='JOURNAL_CONTEXT_MISMATCH'):
        execute(path, [row], namespace=namespace)
    assert journal_summary(path)['events'] == 1


def test_existing_reserved_is_held_after_restart(tmp_path, row):
    path = tmp_path/'journal.sqlite'
    execute(path, [row])
    with sqlite3.connect(path) as db:
        db.execute("UPDATE dry_events SET state='RESERVED'")
    assert execute(path, [row])['counts'] == {'HELD': 1}
    assert journal_summary(path)['states'] == {'UNKNOWN_DELIVERY': 1}


def test_interrupted_transaction_does_not_advance_checkpoint(tmp_path, row):
    path = tmp_path/'journal.sqlite'
    with patch.object(core, 'simulate', side_effect=KeyboardInterrupt):
        with pytest.raises(KeyboardInterrupt):
            execute(path, [row], checkpoint_upper=NOW.isoformat())
    with sqlite3.connect(path) as db:
        assert not db.execute("SELECT name FROM sqlite_master WHERE name='dry_checkpoint'").fetchone()
    assert execute(path, [row], checkpoint_upper=NOW.isoformat())['counts'] == {'SIMULATED':1}


def test_checkpoint_and_audit_atomic_and_monotonic(tmp_path, row):
    path = tmp_path/'journal.sqlite'
    execute(path, [row], checkpoint_upper=NOW.isoformat())
    with pytest.raises(core.BridgeError, match='CHECKPOINT_REGRESSION'):
        execute(path, [dict(row, request_key='lead:8')],
                checkpoint_upper='2026-12-15T10:00:00Z')
    summary = journal_summary(path)
    assert summary['events'] == summary['runs'] == 1
    assert summary['checkpoint'] == NOW.isoformat()
    with sqlite3.connect(path) as db:
        assert db.execute('SELECT count(*) FROM dry_audit').fetchone()[0] == 1


def test_corrupt_or_foreign_database_and_wrong_key(tmp_path, row):
    path = tmp_path/'corrupt.sqlite'
    path.write_bytes(b'sensitive-placeholder')
    with pytest.raises(core.BridgeError) as error:
        execute(path, [row])
    assert str(error.value) == 'JOURNAL_UNAVAILABLE'
    foreign = tmp_path/'foreign.sqlite'
    with sqlite3.connect(foreign) as db:
        db.execute('CREATE TABLE unrelated(client TEXT)')
    with pytest.raises(core.BridgeError, match='FOREIGN_JOURNAL'):
        execute(foreign, [row])
    valid = tmp_path/'valid.sqlite'
    execute(valid, [row])
    with pytest.raises(core.BridgeError, match='JOURNAL_KEY_MISMATCH'):
        execute(valid, [row], secret=b'y'*32)


def test_exact_uint64_and_unix_timestamp():
    assert core.valid_client_id('18446744073709551615')
    assert not core.valid_client_id('18446744073709551616')
    assert not core.valid_client_id(1234567890123456789)
    assert core.unix_seconds('1970-01-01T03:00:01+03:00') == 1
    assert core.unix_seconds('2026-12-12T10:01:00.999999Z') == 1797069660
    body = core.packet('123','18446744073709551615','1970-01-01T00:00:01Z')[1]['file'][1]
    assert b'18446744073709551615' in body


@pytest.mark.parametrize('text', ['[]','true','null','{"a":1,"a":2}',
    '{"a":NaN}','{"a":Infinity}','{"a":{"x":1,"x":2}}','{}\nnot-json'])
def test_strict_json_fails_before_any_db(text):
    with pytest.raises((ValueError, json.JSONDecodeError)):
        json_rows(io.StringIO(text))


def test_json_preserves_client_id_and_input_size():
    cid='18446744073709551615'
    assert json_rows(io.StringIO(json.dumps({'client_id':cid})))[0]['client_id'] == cid
    with pytest.raises(ValueError):
        json_rows(io.StringIO(' '*(512*1024)+'{}'))


def test_mock_dedup_proves_zero_new_reservations():
    assert mock_replay(NOW)['second_already_simulated'] == 1


def test_foreign_delivery_state_blocks_processing(tmp_path, row):
    path = tmp_path/'journal.sqlite'
    execute(path,[row])
    with sqlite3.connect(path) as db:
        db.execute("UPDATE dry_events SET state='SENT'")
    with pytest.raises(core.BridgeError,match='FOREIGN_EVENT_STATE'):
        execute(path,[row])

