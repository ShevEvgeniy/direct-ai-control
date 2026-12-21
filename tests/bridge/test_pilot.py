"""Production pilot policy exercised with synthetic data and no network."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import shutil
import sqlite3
import uuid

import pytest

from packages.bridge.delivery import DeliveryError, DeliveryPolicy, Receipt, prepare_delivery
from packages.bridge.delivery_journal import DeliveryJournal
from packages.bridge.delivery_service import DeliveryService
from packages.bridge.pilot import PilotAuthorization
from test_delivery import Clock, T0, Wire, synthetic_event
from packages.bridge.delivery_transport import MetrikaDeliveryClient


def event(**changes):
    return synthetic_event(paid_origin_proven=True, pilot_evidence={k: True for k in (
        'canonical_need_reviewed', 'manager_actor_verified', 'direct_campaign_confirmed',
        'target_exclusive', 'business_event_exclusive', 'external_history_checked',
        'journal_continuity_confirmed', 'no_prior_or_uncertain_attempt')}, **changes)


def setup(tmp_path, *, namespace='MOCK_DELIVERY'):
    clock = Clock()
    policy = DeliveryPolicy(b'x'*32, 'synthetic.invalid', t0=T0, t0_approved=True,
                            namespace=namespace, mode='SINGLE_EVENT_PILOT')
    journal = DeliveryJournal(tmp_path/'pilot.sqlite', policy)
    candidate = prepare_delivery(event(), policy, clock())
    auth = PilotAuthorization(uuid.uuid4().hex, journal.journal_id,
                              candidate.event_key, candidate.fingerprint, T0,
                              '2026-12-21T11:00:00Z', '2026-12-21T13:00:00Z',
                              'synthetic-explicit-owner-approval')
    wire = Wire()
    client = MetrikaDeliveryClient(exchange=wire, token='synthetic-token')
    service = DeliveryService(journal, client, clock=clock, authorization=auth)
    return service, journal, wire, clock, auth


def test_single_event_restart_and_different_event(tmp_path):
    service, journal, wire, clock, auth = setup(tmp_path)
    assert service.submit(event())['upload_id'] == '777'
    assert service.submit(event(request_key='lead:other'))['delivery_status'] == 'BLOCKED'
    restarted = DeliveryJournal(journal.path, journal.policy)
    again = DeliveryService(restarted, service.client, clock=clock, authorization=auth)
    again.submit(event())
    assert wire.posts == 1
    with sqlite3.connect(journal.path) as con:
        assert con.execute('SELECT consumed_attempt FROM delivery_pilot').fetchone()[0]


@pytest.mark.parametrize('change', [dict(goal_id='1'), dict(counter_id='96671860'),
    dict(target='other'), dict(max_post_attempts=2), dict(max_post_attempts=True),
    dict(mode='TRANSPORT_REHEARSAL'), dict(journal_id='other'), dict(evidence_ref=''),
    dict(expires_at='2026-12-21T11:59:59Z'), dict(not_before='2026-12-21T12:01:00Z'),
    dict(expires_at='2026-12-24T13:00:00Z'), dict(t0='2026-12-19T00:00:00Z')])
def test_invalid_authorization(tmp_path, change):
    service, journal, wire, clock, auth = setup(tmp_path)
    with pytest.raises(DeliveryError):
        DeliveryService(journal, service.client, clock=clock, authorization=replace(auth, **change))
    assert wire.posts == 0


def test_authorization_cannot_be_replaced_after_consumption(tmp_path):
    service, journal, wire, clock, auth = setup(tmp_path)
    service.submit(event())
    with pytest.raises(DeliveryError, match='ALREADY_BOUND'):
        journal.bind_pilot(replace(auth, authorization_id=uuid.uuid4().hex), clock())
    assert wire.posts == 1


def test_no_automatic_next_event_or_authorization(tmp_path):
    service, journal, wire, clock, auth = setup(tmp_path)
    no_auth = DeliveryService(journal, service.client, clock=clock)
    assert no_auth.submit(event())['delivery_status'] == 'BLOCKED'
    assert service.submit(event(request_key='lead:other'))['delivery_status'] == 'BLOCKED'
    assert wire.posts == 0


@pytest.mark.parametrize('field', list(event()['pilot_evidence']))
def test_every_candidate_evidence_is_required(tmp_path, field):
    service, journal, wire, clock, auth = setup(tmp_path)
    row = event()
    row['pilot_evidence'][field] = None
    assert service.submit(row)['delivery_status'] == 'BLOCKED'
    assert wire.posts == 0


@pytest.mark.parametrize('field', ['created', 'first'])
@pytest.mark.parametrize('value', ['2026-12-19T10:00:00Z', T0])
def test_creation_and_qualification_strictly_after_t0(tmp_path, field, value):
    service, journal, wire, clock, auth = setup(tmp_path)
    candidate = prepare_delivery(event(**{field: value}), journal.policy, clock())
    assert 'PRE_T0_CREATION_OR_QUALIFICATION' in candidate.blockers
    service.submit(event(**{field: value}))
    assert wire.posts == 0


def test_expiration_rechecked_before_post(tmp_path):
    service, journal, wire, clock, auth = setup(tmp_path)
    candidate = prepare_delivery(event(), journal.policy, clock())
    row, attempt = journal.reserve(candidate, clock())
    clock.advance(3600)
    assert not journal.begin_sending(candidate.event_key, attempt, clock())
    assert wire.posts == 0


def test_concurrent_callers_have_one_post(tmp_path):
    service, journal, wire, clock, auth = setup(tmp_path)
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda _: service.submit(event()), range(8)))
    assert wire.posts == 1


def test_crash_after_committed_budget_never_reposts(tmp_path):
    service, journal, wire, clock, auth = setup(tmp_path)
    candidate = prepare_delivery(event(), journal.policy, clock())
    row, attempt = journal.reserve(candidate, clock())
    assert journal.begin_sending(candidate.event_key, attempt, clock())
    # Crash before HTTP: conservative budget remains consumed nevertheless.
    clock.advance(61)
    reopened = DeliveryJournal(journal.path, journal.policy)
    assert reopened.recover(clock())['unknown_delivery'] == 1
    again = DeliveryService(reopened, service.client, clock=clock, authorization=auth)
    assert again.submit(event())['delivery_status'] == 'UNKNOWN_DELIVERY'
    assert wire.posts == 0


def test_reservation_crash_before_budget_is_safe(tmp_path):
    service, journal, wire, clock, auth = setup(tmp_path)
    candidate = prepare_delivery(event(), journal.policy, clock())
    row, attempt = journal.reserve(candidate, clock())
    clock.advance(61)
    assert journal.recover(clock())['not_sent'] == 1
    service.submit(event())
    service.submit(event())
    assert wire.posts == 1


@pytest.mark.parametrize('change', ['missing', 'empty', 'corrupt', 'foreign', 'anchor_missing'])
def test_lost_or_replaced_journal_fails_closed(tmp_path, change):
    service, journal, wire, clock, auth = setup(tmp_path)
    if change == 'missing': journal.path.unlink()
    if change == 'empty': journal.path.write_bytes(b'')
    if change == 'corrupt': journal.path.write_bytes(b'not sqlite')
    if change == 'anchor_missing': journal.anchor.unlink()
    if change == 'foreign':
        other = DeliveryJournal(tmp_path/'other.sqlite', journal.policy)
        shutil.copyfile(other.path, journal.path)
    with pytest.raises(DeliveryError):
        service.submit(event())
    with pytest.raises(DeliveryError):
        DeliveryJournal(journal.path, journal.policy)
    assert wire.posts == 0


def test_unknown_upload_requires_explicit_recovery(tmp_path):
    service, journal, wire, clock, auth = setup(tmp_path)
    wire.upload_reply = TimeoutError()
    row = service.submit(event())
    assert row['delivery_status'] == 'UNKNOWN_DELIVERY'
    with pytest.raises(DeliveryError, match='RECOVERY_EVIDENCE_REQUIRED'):
        journal.receipt(row['event_key'], Receipt('777', 'PROCESSED', 1, 1, 1), clock())
    service.submit(event(client_id='1234567890123456790'))
    assert journal.get(row['event_key'])['delivery_status'] == 'UNKNOWN_DELIVERY'
    assert wire.posts == 1


def test_pilot_does_not_release_production_gate(tmp_path):
    service, journal, wire, clock, auth = setup(tmp_path, namespace='PRODUCTION_DELIVERY')
    row = service.submit(event())
    assert row['delivery_status'] == 'BLOCKED'
    assert row['safe_error_code'] == 'LIVE_NOT_RELEASED'
    assert wire.posts == 0


def test_missing_metadata_cannot_be_silently_adopted(tmp_path):
    service, journal, wire, clock, auth = setup(tmp_path)
    with sqlite3.connect(journal.path) as con:
        con.execute("DELETE FROM delivery_meta WHERE name='key'")
    with pytest.raises(DeliveryError, match='CONTEXT_MISMATCH'):
        service.submit(event())
    assert wire.posts == 0


def test_restored_pre_attempt_database_does_not_reset_budget(tmp_path):
    service, journal, wire, clock, auth = setup(tmp_path)
    snapshot = tmp_path/'snapshot.sqlite'
    shutil.copyfile(journal.path, snapshot)
    service.submit(event())
    shutil.copyfile(snapshot, journal.path)
    restarted = DeliveryJournal(journal.path, journal.policy)
    again = DeliveryService(restarted, service.client, clock=clock, authorization=auth)
    assert again.submit(event())['delivery_status'] == 'REVIEW_REQUIRED'
    assert wire.posts == 1
