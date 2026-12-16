import json
import pytest

from packages.connectors.bitrix24.attribution_classification import AttributionOptions, classify, summarize_classifications
from packages.connectors.bitrix24.attribution_discovery import discover_fields
from packages.connectors.bitrix24.config import ConfigError


def rule(dimension, value, field='UF_CRM_SYN_BUSINESS', expected='SYN_A', kind='SPECIALIZED_FIELD', confirmed=True):
    return {'dimension': dimension, 'value': value, 'evidence_kind': kind, 'confirmed': confirmed,
            'conditions': [{'field': field, 'op': 'eq', 'value': expected}]}


def test_no_automatic_business_or_direct_from_advertising_or_project():
    result = classify({'SOURCE_ID': 'ADVERTISING', 'UF_CRM_ROISTAT_PROJECT': 'SYN_SHARED'}, AttributionOptions())
    assert all(v['value'] == 'UNKNOWN' for v in result.values())
    with pytest.raises(ConfigError, match='INSUFFICIENT_ATTRIBUTION_EVIDENCE'):
        AttributionOptions(business_mapping={'rules': [rule('traffic_source', 'YANDEX_DIRECT', 'SOURCE_ID', 'ADVERTISING')]})


def test_independent_phone_contact_and_email_delivery():
    options = AttributionOptions(business_mapping={'rules': [
        rule('contact_channel', 'PHONE', 'UF_CRM_SYN_CALL', True, 'TECHNICAL_MARKER'),
        rule('delivery_system', 'ROISTAT_EMAIL', 'UF_CRM_SYN_ROUTE', 'SYN_ROUTE', 'INTEGRATION_SCENARIO')]})
    result = classify({'UF_CRM_SYN_CALL': True, 'UF_CRM_SYN_ROUTE': 'SYN_ROUTE'}, options)
    assert result['contact_channel']['value'] == 'PHONE'
    assert result['delivery_system']['value'] == 'ROISTAT_EMAIL'
    assert result['traffic_source']['value'] == 'UNKNOWN'


def test_conflict_is_preserved_and_unknown_not_mikizol():
    options = AttributionOptions(business_mapping={'rules': [rule('business_direction', 'MIKIZOL'),
        rule('business_direction', 'TD_VZTM', 'UF_CRM_SYN_OTHER', 'SYN_B')]})
    result = classify({'UF_CRM_SYN_BUSINESS': 'SYN_A', 'UF_CRM_SYN_OTHER': 'SYN_B'}, options)
    assert result['business_direction']['value'] == 'CONFLICT'
    assert classify({}, options)['business_direction']['value'] == 'UNKNOWN'
    summary = summarize_classifications([result, classify({}, options)])
    assert summary['business_direction']['joint']['CONFLICT']['CONFLICT'] == 1


def test_responsible_is_never_sufficient_or_exported():
    private = 'SYN_STAFF_PRIVATE'
    options = AttributionOptions(business_mapping={'rules': [rule('business_direction', 'MIKIZOL', 'ASSIGNED_BY_ID', private, 'RESPONSIBLE')]})
    result = classify({'ASSIGNED_BY_ID': private}, options)
    assert result['business_direction']['value'] == 'UNKNOWN'
    assert private not in json.dumps(result) and private not in repr(options)


def test_legacy_source_mapping_remains_tentative_and_independent():
    result = classify({'SOURCE_ID': 'SYN_MAIL'}, AttributionOptions(), legacy_mapping={'SYN_MAIL': 'EMAIL'})
    assert result['contact_channel']['value'] == 'EMAIL'
    assert result['contact_channel']['confidence'] == 'TENTATIVE'
    assert result['business_direction']['value'] == result['traffic_source']['value'] == 'UNKNOWN'


def test_presence_of_email_phone_does_not_classify_contact():
    assert classify({'EMAIL': 'synthetic@example.invalid', 'PHONE': '+70000000000'}, AttributionOptions())['contact_channel']['value'] == 'UNKNOWN'
    with pytest.raises(ConfigError, match='UNSAFE_DIAGNOSTIC_FIELD'):
        AttributionOptions(diagnostic_fields=('EMAIL',))


def test_metadata_discovery_handles_spelling_without_exporting_labels():
    secret = 'SYNTHETIC_PERSON_PRIVATE'
    fields = {'UF_CRM_SYN_MAIL': {'title': 'Email треккинг (Лид) ' + secret, 'type': 'string'},
              'UF_CRM_SYN_ROI': {'formLabel': 'Визит Roistat', 'type': 'string'},
              'UF_CRM_SYN_DEPT': {'listLabel': 'Подразделение', 'type': 'enumeration'}}
    result = discover_fields(fields)
    assert {'EMAIL_TRACKING', 'ROISTAT_VISIT', 'DEPARTMENT'} <= {r['hypothesized_role'] for r in result}
    assert all(r['requires_confirmation'] and not r['values_selected_automatically'] for r in result)
    assert secret not in json.dumps(result)


def test_site_domain_and_linked_deal_category_can_conflict():
    a = rule('business_direction', 'MIKIZOL', 'UF_CRM_SYN_URL', 'https://a.example.invalid', 'SITE_DOMAIN')
    a['conditions'][0]['op'] = 'domain'
    b = rule('business_direction', 'TD_VZTM', 'CATEGORY_ID', 'SYN_B', 'DEAL_CATEGORY')
    options = AttributionOptions(business_mapping={'rules': [a, b]})
    result = classify({'UF_CRM_SYN_URL': 'https://a.example.invalid/private?secret=synthetic'}, options, deal_categories=('SYN_B',))
    assert result['business_direction']['value'] == 'CONFLICT'
    assert 'private' not in json.dumps(result)


def test_delivery_can_be_multiple_and_contact_conflicts_stay_visible():
    options = AttributionOptions(business_mapping={'rules': [
        rule('delivery_system', 'ROISTAT_EMAIL'), rule('delivery_system', 'COMAGIC_UIS'),
        rule('contact_channel', 'EMAIL'), rule('contact_channel', 'PHONE')]})
    result = classify({'UF_CRM_SYN_BUSINESS': 'SYN_A'}, options)
    assert result['delivery_system']['value'] == 'MULTIPLE'
    assert result['contact_channel']['value'] == 'CONFLICT'
