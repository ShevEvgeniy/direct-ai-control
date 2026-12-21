import pytest
from test_sources import settings,FakeReader,Session as LogSession
from packages.bridge.sources import BitrixSource
from packages.bridge.metrika_source import MetrikaSource,VisitIndex,FIELDS
from packages.bridge.core import timestamp
from packages.bridge.qualification_pairs import audit_pairs

def test_all_link_query_only_after_business_proof(settings):
    fake=FakeReader();fake.deals.append(dict(ID='14',LEAD_ID='1',CATEGORY_ID='10',DATE_CREATE='2026-12-12T10:01:00Z',UTM_SOURCE=''))
    source=BitrixSource(settings,reader=fake);source.qualification_enabled=True
    snapshot=source.snapshot(timestamp('2026-12-01T00:00:00Z'),timestamp('2026-12-15T00:00:00Z'))
    reads=[p for m,p in fake.calls if m=='crm.deal.list' and '@CATEGORY_ID' not in p['filter']]
    assert reads and reads[0]['filter']['@LEAD_ID']==['1','5']
    assert len(snapshot.links['lead:1'])==2 and snapshot.coverage['links_complete']

def test_pairs_do_not_merge_distinct_needs_or_expose_contacts(settings):
    fake=FakeReader()
    fake.leads[4]['UF_CRM_LEAD_YM_UID']=fake.leads[0]['UF_CRM_LEAD_YM_UID']
    fake.leads[0]['PHONE']=[{'VALUE':'+7 (999) 000-00-01'}]
    fake.leads[4]['PHONE']=fake.leads[0]['PHONE']
    fake.deals.append(dict(ID='15',LEAD_ID='5',CATEGORY_ID='19',UTM_SOURCE=''))
    source=BitrixSource(settings,reader=fake);source.qualification_enabled=True
    snapshot=source.snapshot(timestamp('2026-12-01T00:00:00Z'),timestamp('2026-12-15T00:00:00Z'))
    result=audit_pairs(snapshot,source,settings,[])
    assert len(result['pairs'])==1 and not result['pairs'][0]['automatic_merge']
    assert result['pairs'][0]['distinct_visible_deals']
    assert '999' not in str(result) and '1234567890123456789' not in str(result)

def test_pilot_extra_logs_fields_do_not_enable_business_writes(settings):
    m=MetrikaSource(settings,'synthetic',session=LogSession(),client_factory=lambda *a,**k:None)
    m.fields=FIELDS+('ym:s:lastAdvEngine','ym:s:lastDirectClickOrder')
    m.guard('POST','/management/v1/counter/123/logrequests',{'source':'visits','fields':','.join(m.fields)})
    for path in ('goals','offline_conversions/upload'):
        with pytest.raises(ValueError):m.guard('POST','/management/v1/counter/123/'+path,{})
    with pytest.raises(ValueError):m.guard('DELETE','/management/v1/counter/123',{})

def test_paid_evidence_is_not_inferred_from_counter_alone(settings):
    index=VisitIndex(settings);when=timestamp('2026-12-12T09:00:00Z')
    index.add('123','1','1234567890123456789',when)
    index.add('123','2','1234567890123456789',when,paid_origin=True)
    assert index.identities[('123','1')].get('paid_origin') is None
    assert index.identities[('123','2')]['paid_origin'] is True
