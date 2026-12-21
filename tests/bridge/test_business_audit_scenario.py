"""Synthetic multichannel inquiry; no identifiers or contacts from a real case."""
from datetime import datetime,timedelta,timezone
import secrets
from packages.bridge.core import event_reasons,run,BUSINESS_RULES
from packages.bridge.sources import canonical_request_key

def scenario():
    now=datetime(2026,6,10,15,tzinfo=timezone.utc)
    created=now-timedelta(hours=5)
    event=dict(business='MIKIZOL',confidence='CONFIRMED',request_key=canonical_request_key('lead','1001'),
      history_complete=True,status='CONVERTED',entries=1,no_reversal=True,
      client_id='1234567890123456789',visit_client_id='1234567890123456789',counter='123',
      unambiguous_visit=True,created=created.isoformat(),first=(created+timedelta(minutes=10)).isoformat(),
      visit=(created+timedelta(minutes=90)).isoformat(),**{k:None for k in BUSINESS_RULES})
    return now,event

def test_visit_after_inquiry_does_not_establish_acquisition():
    now,event=scenario()
    reasons=event_reasons(event,'123',now-timedelta(days=1),now)
    assert 'TIME_ORDER' in reasons and 'REVIEW_RULES' in reasons

def test_lead_and_converted_deal_share_request_identity():
    _,event=scenario()
    assert canonical_request_key('deal','2001',parent_lead='1001')==event['request_key']

def test_unproven_later_call_does_not_reserve_second_conversion(tmp_path):
    now,event=scenario();second=dict(event)
    second['request_key']=canonical_request_key('deal','2001',parent_lead='1001')
    result=run([event,second],tmp_path/'synthetic.sqlite',secrets.token_bytes(32),
      'synthetic.invalid','123',(now-timedelta(days=1)).isoformat(),now,namespace='MOCK')
    assert result['sent']==0 and result['counts'].get('SIMULATED',0)==0

def test_distinct_leads_are_not_automatically_business_duplicates(tmp_path):
    now,event=scenario()
    event.update(visit=(now-timedelta(hours=6)).isoformat(),**{k:True for k in BUSINESS_RULES})
    second=dict(event,request_key=canonical_request_key('lead','1002'))
    result=run([event,second],tmp_path/'synthetic.sqlite',secrets.token_bytes(32),
      'synthetic.invalid','123',(now-timedelta(days=1)).isoformat(),now,namespace='MOCK')
    # Demonstrates the boundary: external uniqueness evidence must be honest.
    assert result['counts'].get('SIMULATED')==2 and result['sent']==0

def test_same_request_has_one_mock_conversion(tmp_path):
    now,event=scenario();event.update(visit=(now-timedelta(hours=6)).isoformat(),**{k:True for k in BUSINESS_RULES})
    second=dict(event,request_key=canonical_request_key('deal','2001',parent_lead='1001'))
    result=run([event,second],tmp_path/'synthetic.sqlite',secrets.token_bytes(32),
      'synthetic.invalid','123',(now-timedelta(days=1)).isoformat(),now,namespace='MOCK')
    assert result['counts'].get('SIMULATED')==1 and result['counts'].get('DUPLICATE_INPUT')==1
