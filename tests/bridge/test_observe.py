from dataclasses import replace
from datetime import timedelta
import json
import pytest
from types import SimpleNamespace

from packages.bridge import observe as o
from packages.bridge.metrika_source import VisitIndex
from packages.bridge.sources import BitrixSource
from test_sources import FakeReader, settings


def scope(settings):
    return replace(settings, main_counter=o.COUNTER, control_counter='96671860')


def test_t0(settings):
    assert o.observe(scope(settings), o.timestamp(o.T0), None, None)['status'] == 'WAIT_T0'
    with pytest.raises(ValueError):
        o.observe(settings, o.timestamp(o.T0), None, None)


@pytest.mark.parametrize('day,expected', [('25','WAIT_LOGS'), ('28','DIRECT_REVIEW')])
def test_weekend(settings,day,expected,tmp_path):
    cfg = scope(settings)
    now = o.timestamp(f'2026-12-{day}T15:00:00+03:00')
    class Reader(FakeReader):
        def read(self,*args,**kwargs):
            rows, meta = super().read(*args,**kwargs)
            return [{k:str(v).replace('2026-12-12','2026-12-25').replace(
                '2026-12-16','2026-12-25') if isinstance(v,str) else v
                     for k,v in row.items()} for row in rows],meta
    reader = Reader()
    reader.deals[0]['DATE_CREATE']='2026-12-25T10:01:00Z'
    crm = BitrixSource(cfg,reader=reader)
    class Logs:
        def validate(self): pass
        def visits(self,start,end):
            assert end == (now.date()-timedelta(days=1)).isoformat()
            idx = VisitIndex(cfg)
            idx.complete = True
            if day == '28':
                idx.add(o.COUNTER,'1','1234567890123456789',o.timestamp('2026-12-25T09:00:00Z'),
                        paid_origin=True,campaign='999')
            return idx
    catalogue=SimpleNamespace(campaigns={'999': {'type': 'TEXT_CAMPAIGN', 'main_counter_linked': True}},
                              confirmed=lambda identity: str(identity)=='999')
    report=o.observe(cfg,now,crm,Logs(),catalogue)
    assert report['cases'][0]['state']==expected
    assert bool(report['first_review']) == (day=='28')
    o.save(tmp_path, now, report)
    raw=(tmp_path/'latest.json').read_text()
    assert '1234567890123456789' not in raw
    assert json.loads(raw)['sent']==0
    o.save(tmp_path, now, dict(status='FAILED'))
    assert 'first_review' not in json.loads((tmp_path/'latest.json').read_text())


def test_old_lead():
    now=o.timestamp(o.T0)+timedelta(days=3)
    assert o.inspect(dict(created=o.T0,first=(now-timedelta(days=1)).isoformat()),
                     {},None,now)[0]=='TIME_REVIEW'
