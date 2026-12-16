"""Structural replay, generated from scratch: no production cards or measurements."""
from datetime import datetime, timezone
import json

from test_quality import FakeCRM, CONFIG
from packages.connectors.bitrix24.attribution_classification import AttributionOptions
from packages.connectors.bitrix24.quality import collect_quality, QualityOptions
from packages.connectors.bitrix24.quality_identifiers import CLIENT, ROISTAT
from packages.connectors.bitrix24.quality_period import Period
from packages.connectors.bitrix24.quality_reports import render


def test_mixed_business_and_delivery_with_a_dominant_template_value():
    crm = FakeCRM()
    crm.leads, crm.deals, crm.histories = [], [], {}
    for i in range(30):
        crm.leads.append({'ID': str(i + 1), CLIENT: '{metrikaClientId}' if i < 18 else str(600000000000000000 + i),
            ROISTAT: str(500000000000000000 + i), 'COMMENTS': '',
            'DATE_CREATE': '2025-04-02T00:00:00+03:00' if i < 15 else '2025-04-20T00:00:00+03:00',
            'DATE_MODIFY': '2025-05-01T00:00:00+03:00',
            'STATUS_ID': 'CONVERTED' if i % 4 == 0 else 'SYN_OPEN', 'SOURCE_ID': 'SYN_UNREGISTERED',
            'UF_CRM_SYN_DIRECTION': 'SYN_A' if i < 15 else 'SYN_B' if i < 28 else '',
            'UF_CRM_SYN_ROUTE': ('SYN_MAIL', 'SYN_CALL', 'SYN_FORM')[i % 3],
            'UF_CRM_SYN_CONTACT': 'SYN_PHONE' if i % 3 in (0, 1) else 'SYN_FORM'})
    rules = [{'dimension': 'business_direction', 'value': value, 'evidence_kind': 'SPECIALIZED_FIELD',
              'confirmed': True, 'conditions': [{'field': 'UF_CRM_SYN_DIRECTION', 'value': raw}]}
             for value, raw in (('MIKIZOL', 'SYN_A'), ('TD_VZTM', 'SYN_B'))]
    rules += [{'dimension': 'delivery_system', 'value': value, 'evidence_kind': 'INTEGRATION_SCENARIO',
               'confirmed': True, 'conditions': [{'field': 'UF_CRM_SYN_ROUTE', 'value': raw}]}
              for value, raw in (('ROISTAT_EMAIL', 'SYN_MAIL'), ('ROISTAT_CALL', 'SYN_CALL'), ('WEBSITE_FORM', 'SYN_FORM'))]
    rules += [{'dimension': 'contact_channel', 'value': value, 'evidence_kind': 'TECHNICAL_MARKER',
               'confirmed': True, 'conditions': [{'field': 'UF_CRM_SYN_CONTACT', 'value': raw}]}
              for value, raw in (('PHONE', 'SYN_PHONE'), ('WEB_FORM', 'SYN_FORM'))]
    result = collect_quality(CONFIG, Period.build('2025-04-01', '2025-04-28'), QualityOptions(history_mode='off'),
        client=crm, now=datetime(2025, 5, 2, tzinfo=timezone.utc),
        attribution=AttributionOptions(business_mapping={'rules': rules}, comparison_date='2025-04-15'))
    data = result['attribution']
    assert data['identifier_diagnostics']['frequency'][CLIENT]['max_frequency'] == 18
    assert data['classification']['business_direction']['counts']['UNKNOWN'] == 2
    assert len([n for n in data['classification']['delivery_system']['counts'].values() if n]) == 3
    assert any(row['contact_channel'] == 'PHONE' and row['delivery_system'] == 'ROISTAT_EMAIL'
               for row in data['classification_cross'])
    assert result['unknown_source_codes'] == ['SYN_UNREGISTERED']
    assert all('{metrikaClientId}' not in content for content in render(result).values())
