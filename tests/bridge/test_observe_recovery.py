"""Outages/retries use complete cohort rebuilds; no upload or raw identifiers."""
import json
import sys
from datetime import timedelta
from types import SimpleNamespace
from dataclasses import replace

import pytest

from packages.bridge import observe as o
from packages.bridge.metrika_source import VisitIndex, SOURCE_FIELDS, MetrikaSource, FIELDS
from packages.bridge.sources import BitrixSource, SourceError
from packages.bridge.observer_direct import DirectCatalogue
from test_sources import FakeReader, settings
from test_observe import scope


CAT = SimpleNamespace(campaigns={'999': {'type': 'TEXT_CAMPAIGN', 'main_counter_linked': True}},
                      confirmed=lambda identity: str(identity)=='999')
LAST = o.timestamp('2026-12-23T20:30:00Z')


def scenario(settings, now, *, first=None, delayed=False, catalogue=CAT):
    cfg = scope(settings)
    born = LAST + timedelta(minutes=5)
    first = first or born+timedelta(minutes=5)
    class Reader(FakeReader):
        def __init__(self):
            super().__init__()
            self.leads = self.leads[:1]
            self.leads[0].update(DATE_CREATE=born.isoformat(), DATE_MODIFY=first.isoformat())
            self.deals = [dict(self.deals[0], DATE_CREATE=first.isoformat())]
        def read(self, *args, **kwargs):
            rows, meta = super().read(*args, **kwargs)
            for row in rows:
                if row.get('CREATED_TIME') == '2026-12-12T10:00:00Z': row['CREATED_TIME']=born.isoformat()
                if row.get('CREATED_TIME') == '2026-12-12T10:01:00Z': row['CREATED_TIME']=first.isoformat()
            return rows, meta
    crm = BitrixSource(cfg, reader=Reader())
    class Logs:
        def validate(self): pass
        def visits(self, start, end):
            if delayed: raise SourceError('LOGS_EXPORT_PENDING')
            index = VisitIndex(cfg)
            index.complete = True
            index.add(o.COUNTER, '1', '1234567890123456789', born-timedelta(hours=1),
                      paid_origin=True, campaign='999', source_evidence={
                          'ym:s:lastDirectPlatformType': 'search'})
            return index
    return o.observe(cfg, now, crm, Logs(), catalogue)


@pytest.mark.parametrize('hours', [1, 16, 49, 72, 168])
def test_outages_rebuild_full_cohort(settings, hours):
    now=LAST+timedelta(hours=hours)
    report=scenario(settings, now)
    assert report['cases'][0]['state']=='DIRECT_REVIEW'
    assert report['since']==max(o.timestamp(o.T0), now-timedelta(days=20)).isoformat()
    assert report['scan']=='FULL_ELIGIBLE_COHORT_NO_48H_CHECKPOINT'
    assert report['cases'][0]['business_rules']['never_sent']=='UNKNOWN'
    assert report['cases'][0]['business_rules']['sender_exclusive']=='UNKNOWN'
    assert report['cases'][0]['ready_to_send'] is False


def test_qualification_after_seven_day_outage(settings):
    now=LAST+timedelta(days=7)
    row=scenario(settings,now,first=now-timedelta(hours=1))['cases'][0]
    assert row['state']=='DIRECT_REVIEW'
    assert row['qualified']==(now-timedelta(hours=1)).isoformat()


def test_logs_delay_error_retry_and_replay(settings,tmp_path):
    now=LAST+timedelta(days=3)
    delayed=scenario(settings,now,delayed=True)
    assert delayed['status']=='INCOMPLETE_LOGS' and delayed['cases'][0]['state']=='WAIT_LOGS'
    failed=o.save(tmp_path,now,delayed)
    first=o.save(tmp_path,now,scenario(settings,now))
    again=o.save(tmp_path,now,scenario(settings,now))
    assert len(first['cases'])==len(again['cases'])==1
    assert first['cases'][0]['ref']==again['cases'][0]['ref']==failed['cases'][0]['ref']
    assert first['sent']==again['sent']==0
    for name in ('latest.json','latest-report.md','candidate-summary.csv'):
        raw=(tmp_path/name).read_text(encoding='utf-8')
        assert '1234567890123456789' not in raw and 'lead:1' not in raw
        assert again['run_id'] in raw
    o.save(tmp_path,now,dict(status='FAILED'))
    assert 'CASE-' not in (tmp_path/'latest-report.md').read_text(encoding='utf-8')


@pytest.mark.parametrize('catalogue', [None, SimpleNamespace(campaigns={},confirmed=lambda _:False)])
def test_unknown_campaign_account_or_counter_cannot_be_candidate(settings,catalogue):
    report=scenario(settings,LAST+timedelta(days=1),catalogue=catalogue)
    assert report['cases'][0]['state']=='CAMPAIGN_REVIEW' and report['first_review'] is None


@pytest.mark.parametrize('evidence,paid,expected', [
 ({'ym:s:lastDirectPlatformType':'search'},True,'DIRECT_SEARCH'),
 ({'ym:s:lastDirectPlatformType':'context'},True,'DIRECT_NETWORK'),
 ({'ym:s:lastDirectConditionType':'retargeting'},True,'DIRECT_RETARGETING'),
 ({'ym:s:lastTrafficSource':'organic','ym:s:lastSearchEngineRoot':'yandex'},False,'SEO_YANDEX'),
 ({'ym:s:lastTrafficSource':'organic','ym:s:lastSearchEngineRoot':'google'},False,'SEO_GOOGLE'),
 ({'ym:s:lastTrafficSource':'direct'},False,'DIRECT_VISIT'),
 ({'ym:s:lastTrafficSource':'referral'},False,'REFERRAL'),
 ({'ym:s:lastTrafficSource':'email'},False,'EMAIL'),
 ({'ym:s:lastTrafficSource':'social'},False,'OTHER'),
 ({},False,'UNKNOWN'), ({},True,'UNKNOWN')])
def test_channel_requires_documented_evidence(evidence,paid,expected):
    assert o.channel(dict(paid_origin=paid,source_evidence=evidence))==expected


def test_t0_never_queries_sources(settings):
    for delta in (-1,0):
        assert o.observe(scope(settings),o.timestamp(o.T0)+timedelta(seconds=delta),None,None)['status']=='WAIT_T0'


@pytest.mark.skipif(sys.platform!='win32',reason='Windows file locking')
def test_manual_and_task_runs_cannot_overlap(tmp_path):
    with o.run_lock(tmp_path) as acquired:
        assert acquired
        with o.run_lock(tmp_path) as second: assert not second
    with o.run_lock(tmp_path) as after: assert after


class Reply:
    status_code=200
    def __init__(self,data): self.data=data
    def iter_content(self,n):yield json.dumps(self.data).encode()
    def close(self): pass


class DirectWire:
    def __init__(self):self.calls=[];self.wrong_login=False;self.duplicate=False
    def post(self,url,**kwargs):
        assert kwargs['json']['method']=='get'
        assert kwargs['headers']['Client-Login']=='mymikizol'
        assert kwargs['allow_redirects'] is False
        self.calls.append(url)
        if url.endswith('/clients'):
            result={'Clients':[{'Login':'other' if self.wrong_login else 'mymikizol'}]}
        elif url.endswith('/strategies'):result={'Strategies':[{'Id':77,'CounterIds':{'Items':[64419943]}}]}
        else:
            item={'Id':999,'Type':'TEXT_CAMPAIGN','State':'ON','TextCampaign':{'PackageBiddingStrategy':{'StrategyId':77}}}
            result={'Campaigns':[item,item] if self.duplicate else [item]}
        return Reply({'result':result})


def test_direct_account_and_portfolio_counter_binding():
    wire=DirectWire();catalogue=DirectCatalogue('synthetic-token',session=wire).load()
    assert catalogue.complete and catalogue.confirmed('999') and not catalogue.confirmed('888')
    assert catalogue.calls==3
    assert set(catalogue.campaigns['999'])=={'type','main_counter_linked'}


@pytest.mark.parametrize('problem',['wrong_login','duplicate'])
def test_direct_catalogue_failures_are_not_positive_evidence(problem):
    wire=DirectWire();setattr(wire,problem,True)
    catalogue=DirectCatalogue('synthetic-token',session=wire)
    with pytest.raises(SourceError):catalogue.load()
    assert not catalogue.confirmed('999')


def test_source_enum_storage_discards_unexpected_values(settings):
    index=VisitIndex(settings)
    index.add('123','1','1234567890123456789',LAST,source_evidence={
        'ym:s:lastTrafficSource':'email','ym:s:lastDirectConditionType':'private@example.org',
        'ym:s:startURL':'https://example.org/private'})
    raw=json.dumps(index.by_client)
    assert 'private' not in raw and 'startURL' not in raw


@pytest.mark.parametrize('status',['created','processing','awaiting_retry'])
def test_existing_pending_export_does_not_create_duplicate(settings,status):
    source=object.__new__(MetrikaSource)
    source.settings=settings;source.fields=FIELDS+SOURCE_FIELDS
    job={'source':'visits','status':status,'date1':'2026-12-01','date2':'2026-12-30',
         'fields':list(source.fields)}
    source.get=lambda *a,**k:{'requests':[job]}
    with pytest.raises(SourceError,match='LOGS_EXPORT_PENDING'):
        source.visits('2026-12-02','2026-12-20')
