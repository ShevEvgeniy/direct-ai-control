"""Deterministic, synthetic-only end-to-end demonstration; no configuration or network."""
import json
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from packages.connectors.bitrix24.attribution_qualified import qualification_events
from .adapter import from_crm
from .config import Settings
from .core import timestamp
from .delivery import DeliveryPolicy, Reconciliation
from .delivery_journal import DeliveryJournal
from .delivery_service import DeliveryService
from .delivery_transport import MetrikaDeliveryClient, WireReply
from .metrika_source import VisitIndex
from .qualification import qualify


class SyntheticWire:
    def __init__(self, timeout=False):
        self.timeout, self.posts, self.gets = timeout, 0, 0

    def __call__(self, request):
        if request.method == 'POST':
            self.posts += 1
            if self.timeout:
                raise TimeoutError()
        else:
            self.gets += 1
        status = 'UPLOADED' if request.method == 'POST' else 'PROCESSED'
        body = {'uploading': dict(id=777, status=status, source_quantity=1,
                                 line_quantity=1, linked_quantity=int(status == 'PROCESSED'),
                                 type='BASIC', client_id_type='CLIENT_ID')}
        return WireReply(200, json.dumps(body).encode())


def synthetic_qualified_event(now):
    settings = Settings(b'x' * 32, '64419943', '96671860', 'synthetic.invalid',
                        'synthetic.invalid', 'Europe/Moscow', mik_categories=frozenset({'1'}))
    lead = dict(ID='101', STATUS_ID='CONVERTED', DATE_CREATE='2026-12-21T10:00:00Z',
                UF_CRM_LEAD_YM_UID='1234567890123456789')
    rows = [dict(ID='1', TYPE_ID='1', STATUS_ID='NEW', CREATED_TIME=lead['DATE_CREATE']),
            dict(ID='2', TYPE_ID='2', STATUS_ID='CONVERTED', CREATED_TIME='2026-12-21T10:01:00Z')]
    history = qualification_events(lead, rows, {'pagination_complete': True}, 'CONVERTED')
    visits = VisitIndex(settings)
    visits.add(settings.main_counter, '201', lead['UF_CRM_LEAD_YM_UID'],
               timestamp('2026-12-21T09:00:00Z'))
    visits.complete = True
    matches = visits.matches(lead, history)
    assert len(matches) == 1 and history['complete']
    event = from_crm(lead, {'business_direction': {'value': 'MIKIZOL', 'confidence': 'CONFIRMED'}},
                     history, {'request_key': 'lead:101'}, matches[0])
    qualify([event], {'lead:101': [dict(ID='301', LEAD_ID='101', CATEGORY_ID='1',
                                     DATE_CREATE='2026-12-21T10:00:30Z')]},
            settings, {}, now, links_complete=True)
    assert all(event[k] is True for k in ('manager_confirmed', 'commercial', 'unique_request'))
    assert event['sender_exclusive'] is None and event['never_sent'] is None
    return event


def run_demo(directory=None):
    if directory is None:
        with TemporaryDirectory(prefix='acc00621-synthetic-') as temp:
            return run_demo(Path(temp))
    directory = Path(directory)
    now = timestamp('2026-12-21T12:00:00Z')
    baseline = synthetic_qualified_event(now)
    # Only this synthetic fixture gets positive sender evidence. ACC-005 policy is unchanged.
    event = dict(baseline, synthetic=True, sender_exclusive=True, never_sent=True)
    policy = DeliveryPolicy(b'x' * 32, 'synthetic.invalid', t0='2026-12-20T00:00:00Z',
                            t0_approved=True, namespace='MOCK_DELIVERY')
    results = {}
    for scenario, timeout in (('success', False), ('timeout', True)):
        path = directory / (scenario + '.sqlite')
        if path.exists():
            raise ValueError('DEMO_REQUIRES_FRESH_DIRECTORY')
        wire = SyntheticWire(timeout)
        client = MetrikaDeliveryClient(exchange=wire, token='synthetic-only-token')
        journal = DeliveryJournal(path, policy)
        service = DeliveryService(journal, client, clock=lambda: now)
        row = service.submit(event)
        initial = row['delivery_status']
        processed = None
        if not timeout:
            now += timedelta(seconds=6)
            row = service.poll(row['event_key'])
            processed = row['delivery_status']
            assert processed == 'PROCESSED' and row['reconciliation_status'] == 'PENDING'
            row = service.reconcile(row['event_key'], Reconciliation(
                '777', True, True, True, True, True, 'synthetic-registration-and-visit-proof'))
        before = wire.posts
        reopened = DeliveryJournal(path, policy)
        restarted = DeliveryService(reopened, client, clock=lambda: now)
        restarted.recover()
        replay = restarted.submit(event)
        assert wire.posts == before == 1
        assert replay['delivery_status'] == ('UNKNOWN_DELIVERY' if timeout else 'RECONCILED')
        results[scenario] = dict(initial_status=initial, processing_status=processed,
                                 restart_status=replay['delivery_status'], mock_posts=wire.posts,
                                 mock_gets=wire.gets, replay_posts=wire.posts - before,
                                 real_sends=0, journal=reopened.summary())
    results.update(synthetic_only=True, real_sends=0, source_sender_exclusive='UNKNOWN',
                   source_never_sent='UNKNOWN', qualification_source='ACC-005.3',
                   original_unknowns_preserved=(baseline['sender_exclusive'] is None
                                               and baseline['never_sent'] is None))
    return results
