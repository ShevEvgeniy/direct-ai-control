from copy import deepcopy
from datetime import timedelta
import pytest
from test_sources import settings
from packages.bridge.core import timestamp
from packages.bridge.qualification import qualify, relationship

NOW=timestamp('2026-12-16T10:00:00Z')
def event(key='lead:1'):
    return dict(business_evidence={},business='MIKIZOL',confidence='CONFIRMED',
      history_complete=True,no_reversal=True,status='CONVERTED',entries=1,
      first='2026-12-12T10:01:00Z',created='2026-12-12T10:00:00Z',request_key=key,
      sender_exclusive=True,never_sent=True)
def deal(did='11',lead='1',**kwargs):
    return dict(ID=did,LEAD_ID=lead,CATEGORY_ID='19',DATE_CREATE='2026-12-12T10:01:00Z',**kwargs)

def test_approved_policy_automatic_but_no_delivery_authority(settings):
    e=event();qualify([e],{'lead:1':[deal()]},settings,{},NOW,links_complete=True)
    assert e['manager_confirmed'] is e['commercial'] is e['unique_request'] is True
    assert e['sender_exclusive'] is e['never_sent'] is None
    assert e['qualification']['revenue'] == e['qualification']['revenue_recipient']=='UNKNOWN'

@pytest.mark.parametrize('change',[{'entries':2},{'no_reversal':False},{'history_complete':False}])
def test_history_failure_is_not_manual_confirmation(settings,change):
    e=dict(event(),**change);qualify([e],{'lead:1':[deal()]},settings,{},NOW,links_complete=True)
    assert e['manager_confirmed'] is e['commercial'] is e['unique_request'] is None

def test_unknown_links_cannot_auto_prove_unique(settings):
    e=event();qualify([e],{'lead:1':[deal()]},settings,{},NOW)
    assert e['commercial'] is True and e['unique_request'] is None

def test_repeat_purchase_has_new_deal_not_new_customer(settings):
    events=[event(),event('lead:2')]
    links={'lead:1':[deal()],'lead:2':[deal('12','2')]}
    facts={key:{'UF_CRM_1687436365':'1454','_relationship_schema_confirmed':True} for key in links}
    qualify(events,links,settings,{},NOW,links_complete=True,lead_facts=facts)
    assert all(e['unique_request'] is True and e['qualification']['relationship']=='EXISTING' for e in events)

def test_old_deal_is_attached_interaction(settings):
    e=event();d=dict(deal(),DATE_CREATE='2026-12-11T10:00:00Z')
    qualify([e],{'lead:1':[d]},settings,{},NOW,links_complete=True)
    assert e['commercial'] is True and e['unique_request'] is False

def test_shared_or_multiple_links_cannot_prove_unique(settings):
    e=event();qualify([e],{'lead:1':[deal(),deal('12')]},settings,{},NOW,links_complete=True)
    assert e['commercial'] is True and e['unique_request'] is None
    e=event();qualify([e],{'lead:1':[deal()],'lead:2':[deal()]},settings,{},NOW,links_complete=True)
    assert e['unique_request'] is None

def test_late_deal_does_not_rewrite_first_qualification(settings):
    e=event();d=dict(deal(),DATE_CREATE='2026-12-13T10:00:00Z')
    qualify([e],{'lead:1':[d]},settings,{},NOW,links_complete=True)
    assert e['unique_request'] is None and e['qualification']['reason']=='DEAL_CREATED_AFTER_FIRST_CONFIRMATION'

def test_handoff_needs_real_ad_evidence_not_review_label(settings):
    d=dict(deal(),CATEGORY_ID='10');links={'lead:1':[d]};e=event()
    qualify([e],links,settings,{},NOW,links_complete=True)
    ref=e['qualification']['ref']
    review={ref:dict(relationship='EXISTING',origin='MIK_AD',recipient='TD_VZTM',need='NEW',basis='BOTH')}
    e=event();qualify([e],links,settings,review,NOW,links_complete=True)
    assert e['unique_request'] is True and e['transfer_unverified'] is True
    e=dict(event(),paid_origin_proven=True)
    qualify([e],links,settings,review,NOW,links_complete=True)
    assert e['unique_request'] is True and e['qualification']['origin_business']=='MIKIZOL'
    assert e['qualification']['recipient']=='TD_VZTM' and e['qualification']['revenue']=='UNKNOWN'

def test_customer_without_prior_shipments_not_called_existing_buyer():
    assert relationship({'UF_CRM_1687436365':'1455','_relationship_schema_confirmed':True})[0]=='UNKNOWN'
    assert relationship({'UF_CRM_1687436365':'4540','_relationship_schema_confirmed':True})[0]=='NEW'
    assert relationship({'UF_CRM_1687436365':'1454'})[0]=='UNKNOWN'

def test_invisible_handoff_review_is_not_a_proven_ad_source(settings):
    e=event();qualify([e],{},settings,{},NOW)
    ref=e['qualification']['ref']
    review={ref:dict(relationship='EXISTING',origin='MIK_AD',recipient='TD_VZTM',need='NEW',basis='BOTH')}
    e=event();qualify([e],{},settings,review,NOW)
    assert e['qualification']['origin']=='UNKNOWN'
    assert e['qualification']['review_origin_claim']=='MIK_AD'
    assert e['unique_request'] is None and e['commercial'] is None


def test_pipeline_move_invalidates_recipient_review(settings):
    original = dict(deal(), CATEGORY_ID='10')
    e = dict(event(), paid_origin_proven=True)
    qualify([e], {'lead:1': [original]}, settings, {}, NOW, links_complete=True)
    old_ref = e['qualification']['ref']
    review = {old_ref: dict(relationship='EXISTING', origin='MIK_AD',
                           recipient='TD_VZTM', need='NEW', basis='CRM')}
    qualify([e], {'lead:1': [original]}, settings, review, NOW, links_complete=True)
    assert not e.get('transfer_unverified')
    moved = dict(original, CATEGORY_ID='11')
    qualify([e], {'lead:1': [moved]}, settings, review, NOW, links_complete=True)
    assert e['qualification']['ref'] != old_ref
    assert e['qualification']['recipient'] == 'UNKNOWN'
    assert e['transfer_unverified'] is True
    assert e['unique_request'] is True
    assert e['sender_exclusive'] is e['never_sent'] is None
