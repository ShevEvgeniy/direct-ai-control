from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from packages.bridge.core import packet, timestamp, run
from packages.bridge.adapter import window, from_crm

NOW = timestamp('2026-12-16T10:00:00Z')
START = '2026-12-01T00:00:00Z'


class TestBridge(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / 'test.db'
        self.row = from_crm(
            dict(STATUS_ID='CONVERTED', DATE_CREATE='2026-12-12T10:00:00Z',
                 UF_CRM_LEAD_YM_UID='1234567890'),
            dict(business_direction=dict(value='MIKIZOL', confidence='CONFIRMED')),
            dict(first_confirmed=timestamp('2026-12-12T13:01:00+03:00'),
                 complete=True, entries_observed=1, exits_observed=0),
            dict(request_key='synthetic-request', manager_confirmed=True, commercial=True,
                 unique_request=True, sender_exclusive=True, never_sent=True),
            dict(client_id='1234567890', counter='123', unambiguous=True,
                 time='2026-12-12T09:00:00Z'))

    def check(self, rows, outcome='ok', secret=b'x'*32):
        r = run(rows, self.db, secret, 'synthetic', '123', START, NOW, outcome)
        self.assertEqual(sum(r['counts'].values()), len(rows))
        self.assertEqual(r['sent'], 0)
        return r['counts']

    def test_replay(self):
        r = self.row
        self.assertEqual(self.check([r,r]), {'SIMULATED':1, 'DUPLICATE_INPUT':1})
        self.assertEqual(self.check([r]), {'ALREADY_SIMULATED':1})
        self.assertEqual(self.check([dict(r, first='2026-12-13T00:00:00Z')]), {'CHANGED':1})
        self.assertEqual(self.check([dict(r, request_key='other')]), {'SIMULATED':1})
        for secret in (b'1234567890', b'synthetic-request'):
            self.assertNotIn(secret, self.db.read_bytes())
        with self.assertRaises(ValueError):
            self.check([r], secret=b'y'*32)

    def test_exclusions(self):
        for k, v in [('business','TD_VZTM'), ('business','CONFLICT'), ('confidence','TENTATIVE'),
                     ('history_complete',False), ('first',START), ('first',NOW.isoformat()),
                     ('entries',2), ('status','JUNK'), ('commercial',False), ('no_reversal',False),
                     ('never_sent',None), ('sender_exclusive','true'), ('request_key',''),
                     ('counter','456'), ('visit_client_id','123456'), ('unambiguous_visit',False),
                     ('visit','2026-11-26T10:00:00Z'), ('client_id','Неизвестно'),
                     ('client_id','000000'), ('client_id',1.1)]:
            with self.subTest(k=k,v=v):
                self.assertNotIn('SIMULATED', self.check([dict(self.row, **{k:v})]))

    def test_conflict(self):
        self.assertEqual(self.check([self.row,dict(self.row,commercial=False)]), {'CONFLICT':2})

    def test_timeout(self):
        self.assertEqual(self.check([self.row],'timeout'), {'UNKNOWN_DELIVERY':1})
        self.assertEqual(self.check([self.row]), {'HELD':1})

    def test_rejected(self):
        self.assertEqual(self.check([self.row],'rejected'), {'REJECTED':1})
        self.assertEqual(self.check([self.row]), {'HELD':1})

    def test_race(self):
        with ThreadPoolExecutor(2) as pool:
            reports = list(pool.map(self.check, [[self.row],[self.row]]))
        self.assertEqual(sum(r.get('SIMULATED',0) for r in reports), 1)

    def test_packet(self):
        path, files = packet('123', self.row['client_id'], self.row['first'])
        self.assertIn('/123/', path)
        self.assertEqual(files['file'][1].decode().splitlines(),
                         ['ClientId,Target,DateTime', '1234567890,mikizol_qualified_lead,1797069660'])

    def test_window(self):
        self.assertEqual((NOW-window(NOW,NOW)[0]).days,2)
        self.assertEqual((NOW-window(NOW,NOW,True)[0]).days,21)

    def test_partial(self):
        from packages.bridge.adapter import tick
        from unittest.mock import Mock
        cp = Mock()
        cp.load.return_value = NOW
        with self.assertRaises(ValueError):
            tick(lambda a,b: ([self.row],False), cp, NOW)
        cp.advance.assert_not_called()
        self.assertFalse(self.db.exists())
        tick(lambda a,b: ([self.row],True), cp, NOW, db=self.db, secret=b'x'*32,
             portal='synthetic', counter='123', start=START)
        cp.advance.assert_called_once_with(NOW)
