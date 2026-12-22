"""Only synthetic field/option IDs, never the private CRM mapping."""
import csv
import io
import json
from copy import deepcopy
from dataclasses import replace
from datetime import timedelta

import pytest

from packages.bridge.products import ProductMapping, ProductMappingError, classify, observe_products
from packages.bridge.product_reports import product_files
from packages.bridge.sources import BitrixSource
from packages.bridge import observe as observer
from test_sources import FakeReader, settings
from test_observe import scope
from test_observe_recovery import scenario, LAST


@pytest.fixture
def config():
    return dict(schema_version=1, version='synthetic-v1', categories={
        'PRODUCT_A': 'Synthetic product A', 'PRODUCT_B': 'Synthetic product B'},
        lead=dict(field='UF_CRM_TEST_LEAD', options={
            '101': dict(label='Synthetic product A', category='PRODUCT_A'),
            '102': dict(label='Synthetic product B', category='PRODUCT_B')}),
        deal=dict(field='UF_CRM_TEST_DEAL', options={
            '201': dict(label='Synthetic product A', category='PRODUCT_A'),
            '202': dict(label='Synthetic product B', category='PRODUCT_B')}))


def fields(config, entity):
    return {config[entity]['field']: dict(type='enumeration', isMultiple=False,
        items=[dict(ID=key, VALUE=option['label']) for key, option in config[entity]['options'].items()])}


def classify_values(config, lead, deals, *, lead_fields=None, deal_fields=None):
    return classify(ProductMapping(config), lead, deals,
                    fields(config,'lead') if lead_fields is None else lead_fields,
                    fields(config,'deal') if deal_fields is None else deal_fields)


@pytest.mark.parametrize('lead,deals,state,requested,source', [
    ('101',['201'],'MATCH','PRODUCT_A','LEAD_AND_DEAL'),
    ('102',['202'],'MATCH','PRODUCT_B','LEAD_AND_DEAL'),
    ('101',[],'LEAD_ONLY','PRODUCT_A','LEAD'),
    ('101',[None],'LEAD_ONLY','PRODUCT_A','LEAD'),
    (None,['201'],'DEAL_ONLY','PRODUCT_A','DEAL'),
    (None,[],'UNKNOWN','UNKNOWN','NONE'),
    ('101',['202'],'CONFLICT','UNKNOWN','REVIEW'),
    ('102',['201'],'CONFLICT','UNKNOWN','REVIEW'),
    ('101',['101'],'UNMAPPED','UNKNOWN','REVIEW'),
    ('999',['201'],'UNMAPPED','UNKNOWN','REVIEW'),
    (['101','102'],['201'],'UNMAPPED','UNKNOWN','REVIEW'),
    ('101',[['201','202']],'UNMAPPED','UNKNOWN','REVIEW'),
    ('101',['201','202'],'CONFLICT','UNKNOWN','REVIEW'),
    ('101',['201','201'],'MATCH','PRODUCT_A','LEAD_AND_DEAL'),
    ('101',['201',None],'UNKNOWN','UNKNOWN','REVIEW'),
    (None,['201',None],'UNKNOWN','UNKNOWN','REVIEW'),
    ('',[],'UNKNOWN','UNKNOWN','NONE'),
    (0,['201'],'DEAL_ONLY','PRODUCT_A','DEAL'),
    (101,[201],'MATCH','PRODUCT_A','LEAD_AND_DEAL'),
    (101.0,[201],'UNMAPPED','UNKNOWN','REVIEW')])
def test_consistency_and_entity_specific_ids(config,lead,deals,state,requested,source):
    result=classify_values(config,lead,deals)
    assert result['product_consistency']==state
    assert result['requested_product']==requested and result['product_source']==source
    assert result['sold_product']==result['advertised_product']==result['landing_product']=='UNKNOWN'


def test_conflict_retains_both_sides(config):
    result=classify_values(config,'101',['202'])
    assert result['lead_product']=='PRODUCT_A' and result['deal_product']=='PRODUCT_B'
    assert result['product_confidence']=='LOW'


def test_empty_field_false_is_unknown_without_quality_penalty(config):
    assert classify_values(config,False,[])['product_consistency']=='UNKNOWN'


def test_multiple_goods_do_not_override_selected_dominant_direction(config):
    # The caller's basket is not a valid scalar enum or a way to count dominance.
    result=classify_values(config,'101',['201'])
    assert result['requested_product']=='PRODUCT_A'
    assert classify_values(config,['101','102'],['201'])['product_consistency']=='UNMAPPED'


def test_missing_field_does_not_make_a_bad_lead(config):
    result=classify_values(config,'101',['201'],lead_fields={})
    assert result['product_consistency']=='DEAL_ONLY'
    assert 'commercial' not in result and 'reasons' not in result


def test_changed_option_label_is_not_silently_reused(config):
    actual=fields(config,'lead')
    actual[config['lead']['field']]['items'][0]['VALUE']='Different category'
    result=classify_values(config,'101',['201'],lead_fields=actual)
    assert result['product_consistency']=='UNMAPPED'


def test_new_dictionary_value_is_unknown_without_guessing(config):
    actual=fields(config,'lead')
    actual[config['lead']['field']]['items'].append(dict(ID='999',VALUE='Synthetic product A'))
    result=classify_values(config,'999',['201'],lead_fields=actual)
    assert result['product_consistency']=='UNMAPPED'
    # Unchanged IDs can still be read, but the dictionary change is visible.
    known=classify_values(config,'101',['201'],lead_fields=actual)
    assert known['product_consistency']=='MATCH' and known['product_notes']==['PRODUCT_DICTIONARY_REVIEW']


@pytest.mark.parametrize('change', ['type','multiple','duplicate','renumber'])
def test_incompatible_dictionary_schema(config,change):
    actual=fields(config,'lead');meta=actual[config['lead']['field']]
    if change=='type':meta['type']='string'
    if change=='multiple':meta['isMultiple']=True
    if change=='duplicate':meta['items'].append(meta['items'][0])
    if change=='renumber':meta['items'][0]['ID']='199'
    assert classify_values(config,'101',['201'],lead_fields=actual)['product_consistency']=='UNMAPPED'


def test_mapping_version_tracks_content_and_is_defensively_copied(config):
    mapping=ProductMapping(config);version=mapping.version
    config['version']='synthetic-v2'
    assert mapping.version==version and ProductMapping(config).version!=version


@pytest.mark.parametrize('change', ['no_deal','bad_category','same_field','empty','bad_version'])
def test_invalid_private_mapping(config,change):
    if change=='no_deal':del config['deal']
    if change=='bad_category':config['lead']['options']['101']['category']='UNKNOWN'
    if change=='same_field':config['deal']['field']=config['lead']['field']
    if change=='empty':config['categories']={}
    if change=='bad_version':config['version']='private/path'
    with pytest.raises(ProductMappingError):ProductMapping(config)


def test_private_file_duplicate_keys_and_missing_file(tmp_path,config):
    path=tmp_path/'mapping.json'
    with pytest.raises(ProductMappingError):ProductMapping.load(path)
    path.write_text('{"schema_version":1,"schema_version":2}',encoding='utf-8')
    with pytest.raises(ProductMappingError):ProductMapping.load(path)
    path.write_text(json.dumps(config),encoding='utf-8')
    assert ProductMapping.load(path).version.startswith('synthetic-v1:')


def test_aggregates_are_current_snapshot_and_unique_needs(config):
    product=classify_values(config,'101',['201'])
    case=dict(ref='CASE-synthetic',channel='DIRECT_SEARCH',campaign='999',commercial_need='TRUE',
              business_rules={'unique_request':'TRUE'},**product)
    first=product_files([case,case],run_id='one',checked='now',status='OBSERVED')
    second=product_files([case],run_id='two',checked='later',status='OBSERVED')
    for data in (first,second):
        row=list(csv.DictReader(io.StringIO(data['product-summary.csv'])))[0]
        assert row['observed_cases']==row['commercial_needs']=='1'
    assert len(first)==5
    assert first['product-conflicts.csv'].count('\n')==1


def test_duplicate_conflicting_product_is_one_review_case(config):
    a=dict(ref='CASE-synthetic',**classify_values(config,'101',['201']))
    b=dict(ref='CASE-synthetic',**classify_values(config,'102',['202']))
    data=product_files([a,b],run_id='one',checked='now',status='OBSERVED')
    summary=list(csv.DictReader(io.StringIO(data['product-summary.csv'])))
    assert len(summary)==1 and summary[0]['requested_product']=='UNKNOWN'
    conflicts=list(csv.DictReader(io.StringIO(data['product-conflicts.csv'])))
    assert len(conflicts)==1 and conflicts[0]['product_consistency']=='CONFLICT'


def test_product_data_never_changes_existing_observer_decisions(settings,config,monkeypatch):
    baseline=scenario(settings,LAST+timedelta(days=1))
    original=observer.observe_products
    def product_reader(snapshot,crm,mapping):
        keys=['lead:'+str(lead['ID']) for lead,_ in snapshot.source]
        return {key:classify_values(config,'101',['202']) for key in keys},dict(status='OBSERVED',version='synthetic')
    monkeypatch.setattr(observer,'observe_products',product_reader)
    enriched=scenario(settings,LAST+timedelta(days=1))
    a,b=baseline['cases'][0],enriched['cases'][0]
    for key in ('state','reasons','business_rules','ready_to_send','ref','commercial_need'):
        assert a[key]==b[key]
    assert b['product_consistency']=='CONFLICT' and b['state']=='DIRECT_REVIEW'


def test_all_candidate_and_product_files_are_updated(tmp_path,settings,config):
    report=scenario(settings,LAST+timedelta(days=1))
    report['cases'][0].update(classify_values(config,'101',['201']))
    data=observer.save(tmp_path,LAST+timedelta(days=1),report)
    names=('latest.json','latest-report.md','candidate-summary.csv','product-summary.csv',
           'product-channel-matrix.csv','product-campaign-matrix.csv','product-conflicts.csv','product-coverage.csv')
    for name in names:
        text=(tmp_path/name).read_text(encoding='utf-8')
        if name != 'product-conflicts.csv':
            assert data['run_id'] in text
        assert '1234567890123456789' not in text and 'lead:1' not in text
    observer.save(tmp_path,LAST+timedelta(days=1),dict(status='FAILED'))
    assert 'PRODUCT_A' not in (tmp_path/'product-summary.csv').read_text(encoding='utf-8')


@pytest.mark.parametrize('problem', [None,'missing_field','changed_label','stale','wrong_parent','partial'])
def test_real_product_read_adapter_is_scoped_and_fails_only_analytics(config,problem):
    from types import SimpleNamespace
    lead=dict(ID='1',DATE_MODIFY='synthetic-time')
    group={'business_direction':{'value':'MIKIZOL','confidence':'CONFIRMED'}}
    snapshot=SimpleNamespace(source=((lead,group),),links={'lead:1':({'ID':'7'},)},
                             complete=True,coverage={'links_complete':True})
    before=deepcopy(snapshot.source)
    lf=fields(config,'lead');df=fields(config,'deal')
    if problem=='missing_field':lf={}
    if problem=='changed_label':lf[config['lead']['field']]['items'][0]['VALUE']='Changed category'
    calls=[]
    def read(label,method,params,limit):
        calls.append((method,params))
        assert params['filter']['@ID'] in (['1'],['7'])
        if problem=='partial':raise ValueError('Synthetic read failure')
        if method=='crm.lead.list':
            return [dict(ID='1',DATE_MODIFY='changed' if problem=='stale' else 'synthetic-time',
                         **{config['lead']['field']:'101'})]
        return [dict(ID='7',LEAD_ID='other' if problem=='wrong_parent' else '1',
                     **{config['deal']['field']:'201'})]
    client=SimpleNamespace(allowed_methods=frozenset({'crm.lead.list'}))
    crm=SimpleNamespace(client=client,fields=lf,reader=SimpleNamespace(call=lambda method: {'result':df}),_read=read)
    records,meta=observe_products(snapshot,crm,ProductMapping(config))
    assert snapshot.source==before
    assert client.allowed_methods==frozenset({'crm.lead.list','crm.deal.fields'})
    if problem in ('stale','wrong_parent','partial'):
        assert records=={} and meta['status']=='PRODUCT_READ_INCOMPLETE'
    else:
        expected={None:'MATCH','missing_field':'DEAL_ONLY','changed_label':'UNMAPPED'}[problem]
        assert records['lead:1']['product_consistency']==expected
    if problem=='missing_field':assert not any(method=='crm.lead.list' for method,_ in calls)
