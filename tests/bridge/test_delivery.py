"""Only synthetic events and injected mock replies; network is globally blocked."""
import csv
import hashlib
import io
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta

import pytest

from packages.bridge.core import BUSINESS_RULES, TARGET, timestamp, unix_seconds
from packages.bridge.delivery import (
    COUNTER, DeliveryError, DeliveryPolicy, Receipt, Reconciliation, RecoveryEvidence, prepare_delivery)
from packages.bridge.delivery_journal import DeliveryJournal
from packages.bridge.delivery_service import DeliveryService
from packages.bridge.delivery_transport import (
    MetrikaDeliveryClient, MetrikaHTTPSWire, TransportError, WireReply, validate_csv)

NOW = timestamp('2026-12-21T12:00:00Z')
T0 = '2026-12-20T00:00:00Z'
CID = '1234567890123456789'


def test_full_synthetic_demo_preserves_unknowns_and_restarts(tmp_path):
    from packages.bridge.delivery_demo import run_demo
    result = run_demo(tmp_path)
    assert result['source_sender_exclusive'] == result['source_never_sent'] == 'UNKNOWN'
    assert result['original_unknowns_preserved'] and result['real_sends'] == 0
    assert result['success']['restart_status'] == 'RECONCILED'
    assert result['timeout']['restart_status'] == 'UNKNOWN_DELIVERY'
    assert all(result[k]['mock_posts'] == 1 and result[k]['replay_posts'] == 0
               for k in ('success', 'timeout'))


class Clock:
    def __init__(self):
        self.now = NOW

    def __call__(self):
        return self.now

    def advance(self, seconds=6):
        self.now += timedelta(seconds=seconds)


def synthetic_event(**changes):
    row = dict(request_key='lead:101', synthetic=True, business='MIKIZOL', confidence='CONFIRMED',
               history_complete=True, status='CONVERTED', entries=1, no_reversal=True,
               client_id=CID, visit_client_id=CID, counter=COUNTER, unambiguous_visit=True,
               visit='2026-12-21T09:00:00Z', created='2026-12-21T10:00:00Z',
               first='2026-12-21T10:01:00Z', **{k: True for k in BUSINESS_RULES})
    row.update(changes)
    return row


def reply(status='UPLOADED', uid=777, **extra):
    data = dict(id=uid, status=status, source_quantity=1, line_quantity=1,
                linked_quantity=1 if status == 'PROCESSED' else 0,
                type='BASIC', client_id_type='CLIENT_ID')
    data.update(extra)
    return WireReply(200, json.dumps({'uploading': data}).encode())


class Wire:
    def __init__(self):
        self.calls = []
        self.upload_reply = reply()
        self.status_reply = reply('PROCESSED')

    def __call__(self, request):
        self.calls.append(request)
        result = self.upload_reply if request.method == 'POST' else self.status_reply
        if isinstance(result, BaseException):
            raise result
        return result

    @property
    def posts(self):
        return sum(r.method == 'POST' for r in self.calls)


@pytest.fixture
def harness(tmp_path):
    clock = Clock()
    policy = DeliveryPolicy(b'x' * 32, 'synthetic.invalid', t0=T0,
                            t0_approved=True, namespace='MOCK_DELIVERY')
    journal = DeliveryJournal(tmp_path / 'delivery.sqlite', policy)
    wire = Wire()
    client = MetrikaDeliveryClient(exchange=wire, token='only-synthetic-test-token')
    return DeliveryService(journal, client, clock=clock), journal, wire, clock


def test_success_poll_reconciliation_and_replay(harness):
    service, journal, wire, clock = harness
    event = synthetic_event()
    row = service.submit(event)
    assert row['delivery_status'] == 'UPLOADED' and row['processing_status'] == 'UPLOADED'
    assert row['upload_id'] == '777' and row['retry_count'] == 0
    assert wire.posts == 1
    assert service.submit(event)['upload_id'] == '777' and wire.posts == 1
    assert service.poll(row['event_key'])['processing_status'] == 'UPLOADED'
    clock.advance()
    row = service.poll(row['event_key'])
    assert row['delivery_status'] == 'PROCESSED'
    assert row['reconciliation_status'] == 'PENDING'
    with pytest.raises(DeliveryError, match='RECONCILIATION_EVIDENCE_REQUIRED'):
        service.reconcile(row['event_key'], Reconciliation('777'))
    evidence = Reconciliation('777', True, True, True, True, True, 'synthetic-proof')
    row = service.reconcile(row['event_key'], evidence)
    assert row['delivery_status'] == 'RECONCILED' and row['ad_attribution_status'] == 'UNKNOWN'
    service.submit(event)
    service.poll(row['event_key'])
    assert wire.posts == 1 and journal.summary()['real_sends'] == 0


def test_csv_is_one_event_with_real_first_qualification_time(harness):
    service, journal, wire, _ = harness
    service.submit(synthetic_event(company='synthetic company', phone='synthetic phone', email='synthetic email'))
    request = wire.calls[0]
    assert request.method == 'POST' and request.params == {'type': 'BASIC'}
    assert not request.allow_redirects
    rows = list(csv.reader(io.StringIO(request.files['file'][1].decode())))
    assert rows == [['ClientId', 'Target', 'DateTime'], [CID, TARGET, str(unix_seconds(synthetic_event()['first']))]]
    assert 'only-synthetic' not in repr(request)
    assert CID not in repr(prepare_delivery(synthetic_event(), journal.policy, NOW))


@pytest.mark.parametrize('change', [
    {'client_id': 'unknown'}, {'client_id': 1234567890123456789},
    {'client_id': '18446744073709551616'}, {'client_id': '00000000000000000'},
    {'target': 'other'}, {'counter': '96671860'}, {'status': 'JUNK'},
    {'no_reversal': False}, {'entries': 2}, {'history_complete': False},
    {'unambiguous_visit': False}, {'first': '2026-12-19T10:00:00Z'},
    {'first': '2026-12-21T13:00:00Z'}, {'sender_exclusive': None},
    {'never_sent': None}, {'commercial': 1}, {'synthetic': False},
])
def test_unproven_invalid_or_historical_events_do_not_call_wire(harness, change):
    service, _, wire, _ = harness
    assert service.submit(synthetic_event(**change))['delivery_status'] == 'BLOCKED'
    assert not wire.calls


@pytest.mark.parametrize('status,expected', [(400, 'REVIEW_REQUIRED'), (401, 'BLOCKED'),
    (403, 'BLOCKED'), (429, 'UNKNOWN_DELIVERY'), (500, 'UNKNOWN_DELIVERY')])
def test_http_upload_errors_never_automatically_retry(harness, status, expected):
    service, journal, wire, _ = harness
    wire.upload_reply = WireReply(status, b'synthetic-private-error', {'Retry-After': '20'})
    row = service.submit(synthetic_event())
    assert row['delivery_status'] == expected and row['safe_error_code'] == 'HTTP_' + str(status)
    service.submit(synthetic_event())
    journal.resume()
    service.submit(synthetic_event())
    assert wire.posts == 1
    assert b'synthetic-private-error' not in journal.path.read_bytes()


@pytest.mark.parametrize('failure,code', [(TimeoutError('private'), 'TIMEOUT'),
    (ConnectionError('private'), 'CONNECTION_LOST'), (ValueError('private'), 'TRANSPORT_ERROR')])
def test_unknown_delivery_and_no_retry(harness, failure, code):
    service, _, wire, clock = harness
    wire.upload_reply = failure
    row = service.submit(synthetic_event())
    assert row['delivery_status'] == 'UNKNOWN_DELIVERY' and row['safe_error_code'] == code
    clock.advance(120)
    service.recover()
    service.submit(synthetic_event())
    assert wire.posts == 1


@pytest.mark.parametrize('body', [b'not-json', b'{}', b'{"uploading":{}}',
    b'{"uploading":{"id":true}}', b'{"uploading":{"id":0}}',
    b'{"uploading":{"id":777,"id":778}}'])
def test_missing_id_or_corrupt_response_is_unknown(harness, body):
    service, _, wire, _ = harness
    wire.upload_reply = WireReply(200, body)
    row = service.submit(synthetic_event())
    assert row['delivery_status'] == 'UNKNOWN_DELIVERY' and row['upload_id'] is None
    service.submit(synthetic_event())
    assert wire.posts == 1


def test_known_id_unknown_metadata_can_be_polled_but_not_reposted(harness):
    service, _, wire, _ = harness
    wire.upload_reply = reply(status='UNRECOGNIZED')
    row = service.submit(synthetic_event())
    assert row['upload_id'] == '777' and row['delivery_status'] == 'UNKNOWN_DELIVERY'
    assert service.poll(row['event_key'])['delivery_status'] == 'PROCESSED'
    service.submit(synthetic_event())
    assert wire.posts == 1


def test_linkage_failure_is_not_reconciliation(harness):
    service, _, wire, clock = harness
    row = service.submit(synthetic_event())
    wire.status_reply = reply('LINKAGE_FAILURE', linked_quantity=0)
    clock.advance()
    row = service.poll(row['event_key'])
    assert row['delivery_status'] == row['processing_status'] == 'LINKAGE_FAILURE'
    with pytest.raises(DeliveryError):
        service.reconcile(row['event_key'], Reconciliation('777', True, True, True, True, True, 'proof'))
    service.submit(synthetic_event())
    assert wire.posts == 1


def test_partial_validation_is_held(harness):
    service, _, wire, _ = harness
    wire.upload_reply = reply('PROCESSED', line_quantity=0)
    row = service.submit(synthetic_event())
    assert row['delivery_status'] == 'REVIEW_REQUIRED'
    assert row['safe_error_code'] == 'PARTIAL_OR_UNKNOWN_VALIDATION'
    service.submit(synthetic_event())
    assert wire.posts == 1


def test_changed_or_revoked_crm_never_creates_second_attempt(harness):
    service, journal, wire, _ = harness
    row = service.submit(synthetic_event())
    row = service.submit(synthetic_event(status='JUNK', no_reversal=False))
    assert row['delivery_status'] == 'REVIEW_REQUIRED' and row['upload_id'] == '777'
    assert journal.summary()['attempts'] == 1
    service.submit(synthetic_event())
    assert wire.posts == 1


def test_changed_client_payload_is_held(harness):
    service, _, wire, _ = harness
    service.submit(synthetic_event())
    row = service.submit(synthetic_event(client_id='1234567890123456788', visit_client_id='1234567890123456788'))
    assert row['safe_error_code'] == 'CRM_PAYLOAD_CHANGED' and wire.posts == 1


def test_parallel_submission_one_transport_call(harness):
    service, journal, wire, _ = harness
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(service.submit, [synthetic_event(), synthetic_event()]))
    assert wire.posts == journal.summary()['attempts'] == 1


def test_distinct_request_same_client_target_second_is_not_double_sent(harness):
    service, journal, wire, _ = harness
    first = service.submit(synthetic_event())
    second = service.submit(synthetic_event(request_key='lead:102'))
    assert second['safe_error_code'] == 'PAYLOAD_SECOND_COLLISION'
    assert journal.get(first['event_key'])['delivery_status'] == 'REVIEW_REQUIRED'
    assert wire.posts == 1


def test_upload_id_reused_for_different_payload_is_held(harness):
    service, journal, wire, _ = harness
    first = service.submit(synthetic_event())
    second = service.submit(synthetic_event(request_key='lead:102', first='2026-12-21T10:02:00Z'))
    assert second['delivery_status'] == 'UNKNOWN_DELIVERY'
    assert second['safe_error_code'] == 'UPLOAD_ID_REUSED'
    assert journal.get(first['event_key'])['delivery_status'] == 'REVIEW_REQUIRED'
    assert wire.posts == 2


def test_crash_after_response_before_upload_id_commit(harness, monkeypatch):
    service, journal, wire, clock = harness
    original = journal.receipt
    monkeypatch.setattr(journal, 'receipt', lambda *a, **k: (_ for _ in ()).throw(KeyboardInterrupt()))
    with pytest.raises(KeyboardInterrupt):
        service.submit(synthetic_event())
    key = prepare_delivery(synthetic_event(), journal.policy, clock()).event_key
    assert journal.get(key)['delivery_status'] == 'SENDING'
    assert journal.get(key)['upload_id'] is None
    monkeypatch.setattr(journal, 'receipt', original)
    clock.advance(61)
    assert service.recover()['unknown_delivery'] == 1
    assert service.submit(synthetic_event())['delivery_status'] == 'UNKNOWN_DELIVERY'
    assert wire.posts == 1


def test_reservation_crash_is_known_not_sent(harness):
    service, journal, wire, clock = harness
    candidate = prepare_delivery(synthetic_event(), journal.policy, clock())
    _, attempt = journal.reserve(candidate, clock())
    assert service.recover() == {'not_sent': 0, 'unknown_delivery': 0}
    clock.advance(61)
    assert not journal.begin_sending(candidate.event_key, attempt, clock())
    assert service.recover()['not_sent'] == 1
    row = service.submit(synthetic_event())
    assert row['delivery_status'] == 'UPLOADED' and row['retry_count'] == 1
    assert wire.posts == 1


def test_journal_crash_before_commit_is_atomic(harness, monkeypatch):
    service, journal, wire, _ = harness
    def fail(*args):
        raise KeyboardInterrupt()
    monkeypatch.setattr(journal, '_audit', fail)
    with pytest.raises(KeyboardInterrupt):
        service.submit(synthetic_event())
    assert journal.summary()['states'] == {} and journal.summary()['attempts'] == 0
    assert not wire.calls


def test_stop_before_sending_and_explicit_resume(harness):
    service, journal, wire, clock = harness
    candidate = prepare_delivery(synthetic_event(), journal.policy, clock())
    _, attempt = journal.reserve(candidate, clock())
    journal.stop()
    assert not journal.begin_sending(candidate.event_key, attempt, clock())
    assert service.submit(synthetic_event())['delivery_status'] == 'BLOCKED' and not wire.calls
    journal.resume()
    assert service.submit(synthetic_event())['delivery_status'] == 'UPLOADED'
    assert wire.posts == 1


def test_poll_retry_after_does_not_retry_upload(harness):
    service, _, wire, clock = harness
    row = service.submit(synthetic_event())
    wire.status_reply = WireReply(429, b'private', {'Retry-After': '20'})
    clock.advance()
    row = service.poll(row['event_key'])
    assert row['delivery_status'] == 'UPLOADED' and row['safe_error_code'] == 'HTTP_429'
    count = len(wire.calls)
    clock.advance(10)
    service.poll(row['event_key'])
    assert len(wire.calls) == count
    clock.advance(11)
    wire.status_reply = reply('PROCESSED')
    assert service.poll(row['event_key'])['delivery_status'] == 'PROCESSED'
    assert wire.posts == 1


def test_poll_wrong_upload_id_cannot_confirm_event(harness):
    service, _, wire, clock = harness
    row = service.submit(synthetic_event())
    wire.status_reply = reply('PROCESSED', uid=778)
    clock.advance()
    row = service.poll(row['event_key'])
    assert row['delivery_status'] == 'REVIEW_REQUIRED' and row['upload_id'] == '777'


def test_processing_status_regression_requires_review(harness):
    service, _, wire, _ = harness
    wire.upload_reply = reply('PROCESSED')
    row = service.submit(synthetic_event())
    wire.status_reply = reply('UPLOADED')
    row = service.poll(row['event_key'])
    assert row['delivery_status'] == 'REVIEW_REQUIRED'


def test_default_network_and_production_namespace_cannot_be_enabled(tmp_path):
    wire = Wire()
    policy = DeliveryPolicy(b'x'*32, 'synthetic.invalid', t0=T0, t0_approved=True)
    journal = DeliveryJournal(tmp_path/'production.sqlite', policy)
    service = DeliveryService(journal, MetrikaDeliveryClient(exchange=wire, token='synthetic'), clock=Clock())
    assert service.submit(synthetic_event())['delivery_status'] == 'BLOCKED'
    assert wire.calls == []
    client = MetrikaDeliveryClient()
    with pytest.raises(TransportError, match='NETWORK_DISABLED'):
        client.upload(prepare_delivery(synthetic_event(), policy, NOW).body, now=NOW)
    for kwargs in ({'dry_run': False}, {'upload_enabled': True}, {'counter_id': '96671860'}, {'target': 'other'}):
        with pytest.raises(DeliveryError):
            DeliveryPolicy(b'x'*32, 'synthetic.invalid', **kwargs)


def test_missing_t0_and_unknown_flags_stay_blocked(tmp_path):
    policy = DeliveryPolicy(b'x'*32, 'synthetic.invalid', namespace='MOCK_DELIVERY')
    journal = DeliveryJournal(tmp_path/'no-start.sqlite', policy)
    wire = Wire()
    service = DeliveryService(journal, MetrikaDeliveryClient(exchange=wire, token='synthetic'), clock=Clock())
    event = synthetic_event(sender_exclusive=None, never_sent=None)
    assert service.submit(event)['safe_error_code'] == 'T0_UNAPPROVED'
    assert event['sender_exclusive'] is event['never_sent'] is None
    assert not wire.calls


def test_foreign_dry_run_database_and_context_rejected(tmp_path, harness):
    _, journal, _, _ = harness
    foreign = tmp_path/'dry.sqlite'
    with sqlite3.connect(foreign) as con:
        con.execute('CREATE TABLE dry_events(id TEXT)')
    before = hashlib.sha256(foreign.read_bytes()).digest()
    with pytest.raises(DeliveryError, match='FOREIGN_DELIVERY_JOURNAL'):
        DeliveryJournal(foreign, journal.policy)
    assert before == hashlib.sha256(foreign.read_bytes()).digest()
    for changes in ({'secret': b'y'*32}, {'namespace': 'PRODUCTION_DELIVERY'}, {'t0': '2026-12-19T00:00:00Z'}):
        with pytest.raises(DeliveryError, match='DELIVERY_CONTEXT_MISMATCH'):
            DeliveryJournal(journal.path, replace(journal.policy, **changes))


def test_database_and_repr_do_not_store_open_identifiers(harness):
    service, journal, wire, _ = harness
    row = service.submit(synthetic_event())
    body = journal.path.read_bytes()
    for value in (CID, 'lead:101', 'only-synthetic-test-token', (b'x'*32).hex()):
        assert value.encode() not in body
    assert CID not in json.dumps(row) and CID not in repr(wire.calls[0])
    assert 'only-synthetic-test-token' not in repr(service.client)


@pytest.mark.parametrize('body', [b'', b'ClientId,Target,DateTime,Price\n1,a,2,3\n',
    b'ClientId,Target,DateTime\n1234567890,wrong,1\n',
    b'ClientId,Target,DateTime\nnot-an-id,mikizol_qualified_lead,1\n',
    b'ClientId,Target,DateTime\n1234567890,mikizol_qualified_lead,999999999999\n',
    b'ClientId,Target,DateTime\n1234567890,mikizol_qualified_lead,1\nextra\n'])
def test_malformed_csv_rejected_before_transport(body):
    with pytest.raises(TransportError, match='INVALID_CSV'):
        validate_csv(body, NOW)


def test_restart_reuses_durable_upload_id_without_reposting(harness):
    service, journal, wire, clock = harness
    row = service.submit(synthetic_event())
    reopened = DeliveryJournal(journal.path, journal.policy)
    restarted = DeliveryService(reopened, service.client, clock=clock)
    assert restarted.submit(synthetic_event())['upload_id'] == row['upload_id']
    clock.advance()
    assert restarted.poll(row['event_key'])['delivery_status'] == 'PROCESSED'
    assert wire.posts == 1


def test_stop_before_initial_reservation_can_resume_unattempted_event(harness):
    service, journal, wire, _ = harness
    journal.stop()
    assert service.submit(synthetic_event())['delivery_status'] == 'BLOCKED'
    assert journal.summary()['attempts'] == 0
    journal.resume()
    assert service.submit(synthetic_event())['delivery_status'] == 'UPLOADED'
    assert wire.posts == 1


def test_revoke_during_inflight_response_preserves_id_but_holds(harness):
    service, journal, wire, _ = harness
    def exchange(request):
        wire.calls.append(request)
        service.submit(synthetic_event(status='JUNK', no_reversal=False))
        return reply()
    service.client = MetrikaDeliveryClient(exchange=exchange, token='synthetic')
    row = service.submit(synthetic_event())
    assert row['delivery_status'] == 'REVIEW_REQUIRED' and row['upload_id'] == '777'
    assert wire.posts == 1 and journal.summary()['attempts'] == 1


def test_reconciliation_does_not_accept_truthy_integers(harness):
    service, _, wire, _ = harness
    wire.upload_reply = reply('PROCESSED')
    row = service.submit(synthetic_event())
    with pytest.raises(DeliveryError):
        service.reconcile(row['event_key'], Reconciliation('777', 1, True, True, True, True, 'proof'))


def test_journal_rejects_raw_identity_and_unsanitized_reason(harness):
    _, journal, _, clock = harness
    candidate = prepare_delivery(synthetic_event(), journal.policy, clock())
    for changes in ({'event_key': 'lead:101'}, {'fingerprint': CID}, {'blockers': ('synthetic-private',)}):
        with pytest.raises(DeliveryError, match='INVALID_DELIVERY_CANDIDATE'):
            journal.reserve(replace(candidate, **changes), clock())
    assert journal.summary()['states'] == {}


def test_receipt_cannot_exist_before_sending(harness):
    _, journal, _, clock = harness
    candidate = prepare_delivery(synthetic_event(), journal.policy, clock())
    _, attempt = journal.reserve(candidate, clock())
    with pytest.raises(DeliveryError, match='RECEIPT_BEFORE_SENDING'):
        journal.receipt(candidate.event_key, Receipt('777', 'PROCESSED', 1, 1), clock(), attempt=attempt)


def test_poll_crash_recovers_read_only_lease(harness, monkeypatch):
    service, journal, wire, clock = harness
    row = service.submit(synthetic_event())
    clock.advance()
    original = journal.receipt
    monkeypatch.setattr(journal, 'receipt', lambda *a, **k: (_ for _ in ()).throw(KeyboardInterrupt()))
    with pytest.raises(KeyboardInterrupt):
        service.poll(row['event_key'])
    monkeypatch.setattr(journal, 'receipt', original)
    clock.advance(61)
    service.recover()
    assert service.poll(row['event_key'])['delivery_status'] == 'PROCESSED'
    assert wire.posts == 1


def test_t0_configuration_does_not_read_or_approve_business_rules():
    from types import SimpleNamespace
    settings = SimpleNamespace(secret=b'x'*32, portal='synthetic.invalid', main_counter=COUNTER, target=TARGET)
    p = DeliveryPolicy.from_settings(settings, {'BRIDGE_DELIVERY_T0': T0})
    assert not p.t0_approved and p.namespace == 'PRODUCTION_DELIVERY'
    with pytest.raises(DeliveryError):
        DeliveryPolicy.from_settings(settings, {'BRIDGE_MODE': 'LIVE'})
    with pytest.raises(DeliveryError):
        DeliveryPolicy.from_settings(settings, {'BRIDGE_UPLOAD_ENABLED': 'true'})


def test_https_adapter_fixed_origin_tls_size_and_closed_response():
    class Response:
        status_code = 200
        headers = {}
        closed = False
        def iter_content(self, size):
            yield reply().body
        def close(self):
            self.closed = True
    class FakeSession:
        synthetic_only = True
        def request(self, method, url, **kwargs):
            self.called = (method, url, kwargs)
            return response
    response, session = Response(), FakeSession()
    client = MetrikaDeliveryClient(exchange=MetrikaHTTPSWire(session=session), token='synthetic')
    policy = DeliveryPolicy(b'x'*32, 'synthetic.invalid', t0=T0, t0_approved=True)
    assert client.upload(prepare_delivery(synthetic_event(), policy, NOW).body, now=NOW).upload_id == '777'
    assert session.called[1] == 'https://api-metrika.yandex.net/management/v1/counter/64419943/offline_conversions/upload'
    assert session.called[2]['verify'] is True and session.called[2]['allow_redirects'] is False
    assert response.closed


def test_https_adapter_rejects_real_session_and_missing_binding():
    import requests
    with pytest.raises(TransportError, match='NETWORK_DISABLED'):
        MetrikaHTTPSWire(session=requests.Session())
    with pytest.raises(TransportError, match='NETWORK_DISABLED'):
        MetrikaHTTPSWire()(None)


def test_expired_admission_window_preserves_reconciled_delivery_fact(harness):
    service, _, wire, clock = harness
    wire.upload_reply = reply('PROCESSED')
    row = service.submit(synthetic_event())
    service.reconcile(row['event_key'], Reconciliation('777', True, True, True, True, True, 'synthetic-proof'))
    clock.advance(30*86400)
    row = service.submit(synthetic_event(sender_exclusive=None, never_sent=False))
    assert row['delivery_status'] == 'RECONCILED' and wire.posts == 1


def test_operator_recovery_requires_evidence_and_status_not_a_second_post(harness):
    service, _, wire, _ = harness
    wire.upload_reply = TimeoutError()
    row = service.submit(synthetic_event())
    with pytest.raises(DeliveryError, match='RECOVERY_EVIDENCE_REQUIRED'):
        service.recover_known_upload(row['event_key'], RecoveryEvidence('777'))
    row = service.recover_known_upload(row['event_key'], RecoveryEvidence('777', True, True, True, True, 'synthetic-correlation'))
    assert row['delivery_status'] == 'PROCESSED' and row['upload_id'] == '777'
    assert row['recovery_tag'] and wire.posts == 1
    service.submit(synthetic_event())
    assert wire.posts == 1


def test_failed_operator_recovery_keeps_unknown(harness):
    service, journal, wire, _ = harness
    wire.upload_reply = TimeoutError()
    row = service.submit(synthetic_event())
    wire.status_reply = WireReply(403, b'synthetic-private')
    with pytest.raises(DeliveryError, match='RECOVERY_NOT_CONFIRMED'):
        service.recover_known_upload(row['event_key'], RecoveryEvidence('777', True, True, True, True, 'proof'))
    assert journal.get(row['event_key'])['delivery_status'] == 'UNKNOWN_DELIVERY'
    assert wire.posts == 1
