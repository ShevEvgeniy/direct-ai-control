import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from packages.bridge.config import Settings
from packages.bridge.core import timestamp
from packages.bridge.sources import BitrixSource, SourceError, unknown_review, canonical_request_key
from packages.bridge.scoped import prepare
from packages.bridge.metrika_source import MetrikaSource, VisitIndex, FIELDS


@pytest.fixture
def settings():
    return Settings(b'x'*32,'123','456','example.org','crm.example.org','Europe/Moscow',
                    mik_categories=frozenset({'19'}), demo_categories=frozenset({'27'}),
                    mik_utm=frozenset({'sample-mik'}), excluded_utm=frozenset({'sample-other'}))


class FakeReader:
    def __init__(self):
        self.calls=[];self.partial=False;self.changed=False
        base=dict(DATE_CREATE='2026-12-12T10:00:00Z',DATE_MODIFY='2026-12-16T09:00:00Z',
                  STATUS_ID='CONVERTED',SOURCE_ID='ADVERTISING',UTM_SOURCE='')
        self.leads=[dict(base,ID=str(i),UF_CRM_LEAD_YM_UID='1234567890123456789') for i in range(1,6)]
        self.leads[2]['UTM_SOURCE']='sample-other'
        self.leads[3]['UTM_SOURCE']='sample-mik'
        self.leads[4]['UTM_SOURCE']='sample-mik'
        self.deals=[dict(ID='11',LEAD_ID='1',CATEGORY_ID='19',UTM_SOURCE=''),
                    dict(ID='12',LEAD_ID='3',CATEGORY_ID='19',UTM_SOURCE=''),
                    dict(ID='13',LEAD_ID='4',CATEGORY_ID='27',UTM_SOURCE='')]
    def call(self,method):
        self.calls.append((method,{}))
        return {'result':{k:{} for k in self.leads[0]}}
    def read(self,method,params,limit,**kwargs):
        self.calls.append((method,params))
        if method=='crm.lead.list':
            ids=params['filter'].get('@ID')
            rows=[{k:r[k] for k in params['select'] if k in r}
                  for r in self.leads if ids is None or r['ID'] in ids]
            if self.changed and ids:
                rows[0]['DATE_MODIFY']='2026-12-16T09:01:00Z'
        elif method=='crm.deal.list':
            rows=[row for row in self.deals
                  if str(row['LEAD_ID']) in params['filter'].get('@LEAD_ID', [str(row['LEAD_ID'])])
                  and str(row['CATEGORY_ID']) in params['filter'].get('@CATEGORY_ID', [str(row['CATEGORY_ID'])])]
        elif method=='crm.stagehistory.list':
            owner=params['filter']['OWNER_ID']
            assert owner in ('1','5'), 'Unknown or conflicting history requested'
            rows=[dict(ID='1',TYPE_ID='1',OWNER_ID=owner,STATUS_ID='NEW',
                       CREATED_TIME='2026-12-12T10:00:00Z'),
                  dict(ID='2',TYPE_ID='2',OWNER_ID=owner,STATUS_ID='CONVERTED',
                       CREATED_TIME='2026-12-12T10:01:00Z')]
        else:
            raise AssertionError('Unexpected method')
        return rows,{'pagination_complete':not self.partial,'duplicate_ids':0,
                     'status':'PARTIAL' if self.partial else 'AVAILABLE'}


def test_scope_before_identifiers_and_history(settings):
    fake=FakeReader();source=BitrixSource(settings,reader=fake)
    snapshot=source.snapshot(timestamp('2026-12-01T00:00:00Z'),timestamp('2026-12-15T00:00:00Z'))
    assert snapshot.coverage['confirmed_mik']==2
    details=[p['filter']['@ID'] for m,p in fake.calls if m=='crm.lead.list' and '@ID' in p['filter']]
    assert details==[['1','5']]
    events,excluded=prepare(snapshot.source,source.history_reader,unknown_review,
                            lambda lead,history:[],complete=True,
                            now=timestamp('2026-12-16T10:00:00Z'))
    assert len(events)==2 and excluded=={'OUT_OF_SCOPE':3}
    assert all(e['commercial'] is None and e['manager_confirmed'] is None for e in events)
    before=len(fake.calls)
    prepare(snapshot.source,source.history_reader,unknown_review,lambda l,h:[],
            complete=True,now=timestamp('2026-12-16T10:00:00Z'))
    assert len(fake.calls)==before


@pytest.mark.parametrize('case', ['partial','changed'])
def test_incomplete_or_changed_snapshot_fails_closed(settings,case):
    fake=FakeReader();setattr(fake,case,True)
    source=BitrixSource(settings,reader=fake)
    with pytest.raises(SourceError):
        source.snapshot(timestamp('2026-12-01T00:00:00Z'),timestamp('2026-12-15T00:00:00Z'))
    assert not any(m=='crm.stagehistory.list' for m,p in fake.calls)


def test_modified_query_includes_older_created_leads(settings):
    fake=FakeReader();source=BitrixSource(settings,reader=fake)
    snapshot=source.snapshot(timestamp('2026-12-15T00:00:00Z'),timestamp('2026-12-17T00:00:00Z'),
                             modified=True)
    assert snapshot.coverage['investigated']==5
    params=next(p for m,p in fake.calls if m=='crm.lead.list')
    assert '>=DATE_MODIFY' in params['filter'] and '>=DATE_CREATE' not in params['filter']


def test_visit_index_keeps_ambiguity_and_counter_control(settings):
    index=VisitIndex(settings);index.complete=True
    cid='1234567890123456789'
    index.add('123','1',cid,timestamp('2026-12-12T09:00:00Z'))
    index.add('123','2',cid,timestamp('2026-12-12T09:30:00Z'))
    index.add('456','3',cid,timestamp('2026-12-12T09:40:00Z'))
    lead={'DATE_CREATE':'2026-12-12T10:00:00Z','UF_CRM_LEAD_YM_UID':cid}
    assert len(index.matches(lead,{'first_confirmed':timestamp('2026-12-12T10:01:00Z')}))==3
    index.add('123','1',cid,timestamp('2026-12-12T09:00:00Z'))
    assert len(index.identities)==3
    with pytest.raises(SourceError):
        index.add('123','1','1234567890123456788',timestamp('2026-12-12T09:00:00Z'))


class Response:
    status_code=200
    headers={}
    encoding='utf-8'
    def __init__(self,data=None,lines=None,broken=False):
        self.content=json.dumps(data or {}).encode();self.lines=lines;self.broken=broken
    def close(self):pass
    def iter_lines(self,**kwargs):
        yield from self.lines
        if self.broken:raise OSError('synthetic failure')


class Session:
    def __init__(self):
        self.calls=[];self.wrong_site=False;self.broken=False;self.duplicate_parts=False
    def request(self,method,url,**kwargs):
        self.calls.append((method,url,kwargs.get('params')))
        root=url.split('/counter/')[1]
        counter=root.split('/')[0];tail=root.partition('/')[2]
        job={'request_id':100,'counter_id':int(counter),'source':'visits',
             'date1':'2026-10-20','date2':'2026-12-15','fields':list(FIELDS),
             'status':'processed','size':512,'parts':[{'part_number':0}]}
        if self.duplicate_parts:job['parts'].append({'part_number':0})
        if not tail:
            return Response({'counter':{'id':int(counter),'time_zone_name':'Europe/Moscow',
                            'site':'wrong.example.org' if self.wrong_site else
                            'example.org' if counter=='123' else 'old.example.org'}})
        if tail=='logrequests':return Response({'requests':[job]})
        if tail=='logrequest/100':return Response({'log_request':job})
        if tail.endswith('/download'):
            lines=['\t'.join(FIELDS)]
            if counter=='123':lines+=['1\t18446744073709551615\t2026-12-12 12:00:00']
            return Response(lines=lines,broken=self.broken)
        raise AssertionError('Unexpected API method')


class SDK:
    def __init__(self,token,*,max_retries,transport):
        self.transport=transport
    def _request_json(self,method,path,params):
        response=self.transport(method=method,path=path,params=params)
        return json.loads(response.body)


def source(settings,session):
    return MetrikaSource(settings,'synthetic-token',session=session,client_factory=SDK,sleep=lambda n:None)


@pytest.mark.parametrize('method,tail', [('POST','offline_conversions/upload'),('POST','goals'),
    ('PUT',''),('DELETE','logrequest/100'),('GET','goals')])
def test_upload_goal_and_other_writes_blocked_before_http(settings,method,tail):
    session=Session();api=source(settings,session)
    with pytest.raises(SourceError):
        api.guard(method,'/management/v1/counter/123/'+tail,{})
    assert session.calls==[]


def test_other_counter_and_post_fields_blocked(settings):
    api=source(settings,Session())
    with pytest.raises(SourceError):
        api.guard('GET','/management/v1/counter/999',{})
    with pytest.raises(SourceError):
        api.guard('POST','/management/v1/counter/123/logrequests',
                  {'source':'visits','fields':'ym:s:clientID'})
    assert api.guard('POST','/management/v1/counter/123/logrequests',
                     {'source':'visits','fields':','.join(FIELDS)})=='123'


def test_stream_reuses_proven_export_and_keeps_exact_id(settings):
    session=Session();api=source(settings,session)
    assert api.validate()['123']['available']
    visits=api.visits('2026-10-20','2026-12-15')
    assert visits.complete and '18446744073709551615' in visits.by_client
    assert len(visits.identities)==1
    assert all(r['reused'] for r in api.exports)
    assert all(method=='GET' for method,url,params in session.calls)


def test_wrong_main_site_and_interrupted_stream(settings):
    session=Session();session.wrong_site=True;api=source(settings,session)
    with pytest.raises(SourceError,match='MAIN_COUNTER_SITE_MISMATCH'):
        api.validate()
    session.wrong_site=False;session.broken=True
    with pytest.raises(SourceError,match='LOGS_STREAM_INVALID'):
        api.visits('2026-10-20','2026-12-15')
