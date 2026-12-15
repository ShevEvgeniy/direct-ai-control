import json
from pathlib import Path
import sys
import pytest

from test_quality import FakeCRM, CONFIG, PERIOD, NOW, PRIVATE
from packages.connectors.bitrix24.attribution_classification import AttributionOptions
from packages.connectors.bitrix24.quality import collect_quality, QualityOptions
from packages.connectors.bitrix24.quality_identifiers import CLIENT
from packages.connectors.bitrix24.quality_reports import render, save_quality


def options():
    return AttributionOptions(comparison_date='2026-12-01', business_mapping={'rules': [
        {'dimension': 'business_direction', 'value': 'MIKIZOL', 'evidence_kind': 'SPECIALIZED_FIELD',
         'confirmed': True, 'conditions': [{'field': 'UF_CRM_SYN_BUSINESS', 'value': 'SYN_A'}]},
        {'dimension': 'business_direction', 'value': 'TD_VZTM', 'evidence_kind': 'SPECIALIZED_FIELD',
         'confirmed': True, 'conditions': [{'field': 'UF_CRM_SYN_BUSINESS', 'value': 'SYN_B'}]},
        {'dimension': 'contact_channel', 'value': 'PHONE', 'evidence_kind': 'TECHNICAL_MARKER',
         'confirmed': True, 'conditions': [{'field': 'UF_CRM_SYN_CALL', 'value': True}]},
        {'dimension': 'delivery_system', 'value': 'ROISTAT_EMAIL', 'evidence_kind': 'INTEGRATION_SCENARIO',
         'confirmed': True, 'conditions': [{'field': 'UF_CRM_SYN_ROUTE', 'value': 'SYN_ROUTE_PRIVATE'}]}]},
        status_mapping={'converted_code': 'Q', 'statuses': {'Q': {'group': 'QUALIFIED_CANDIDATE', 'confirmed': False}}})


def test_integrated_reports_are_aggregate_and_legacy_artifacts_remain(tmp_path):
    crm = FakeCRM()
    for i, row in enumerate(crm.leads[:4]):
        row.update(UF_CRM_SYN_BUSINESS='SYN_A' if i < 2 else 'SYN_B',
                   UF_CRM_SYN_CALL=True, UF_CRM_SYN_ROUTE='SYN_ROUTE_PRIVATE')
    crm.leads[2][CLIENT] = '{metrikaClientId}'
    result = collect_quality(CONFIG, PERIOD, QualityOptions(history_mode='full'), client=crm, now=NOW, attribution=options())
    data = result['attribution']
    assert data['classification']['business_direction']['counts']['MIKIZOL'] == 2
    assert data['classification']['business_direction']['counts']['TD_VZTM'] == 2
    assert data['classification']['contact_channel']['counts']['PHONE'] == 4
    assert data['classification']['delivery_system']['counts']['ROISTAT_EMAIL'] == 4
    assert data['qualified']['current_converted'] == 1
    assert data['qualified']['mikizol_current_qualified_acceptable_identifier'] == 1
    assert data['qualified']['first_achievements_with_complete_history'] == 1
    assert data['qualified']['current_linked_deals']['observed_deals'] == 2
    assert data['identifier_diagnostics']['overall']['counts']['clientid_suspicious'] == 1
    files = render(result)
    assert len(files) == 23
    for name in ('ACC-003.4-summary.json', 'ACC-003.4-weekly.csv', 'clientid-format-quality.csv',
                 'field-discovery.csv', 'unresolved-links.csv', 'attribution-readiness.md'):
        assert name in files
    combined = '\n'.join(files.values())
    for private in (*PRIVATE, 'SYN_ROUTE_PRIVATE', '{metrikaClientId}', '77777777777777777777', CONFIG.webhook):
        assert private not in combined
    target = save_quality(result, tmp_path)
    assert len(list(target.iterdir())) == 23
    assert not (tmp_path / 'config').exists() and not (tmp_path / 'database').exists()


def test_discovery_does_not_select_all_crm_fields():
    crm = FakeCRM()
    for row in crm.leads:
        row['UF_CRM_SYN_UNREQUESTED'] = 'SYN_PRIVATE_VALUE'
    result = collect_quality(CONFIG, PERIOD, QualityOptions(history_mode='off'), client=crm, now=NOW, attribution=options())
    selections = [p['select'] for method, p in crm.calls if method == 'crm.lead.list' and '>=DATE_CREATE' in p.get('filter', {})]
    assert selections and all('UF_CRM_SYN_UNREQUESTED' not in selected for selected in selections)
    assert 'SYN_PRIVATE_VALUE' not in json.dumps(result)


def test_legacy_mode_still_has_only_nine_artifacts():
    result = collect_quality(CONFIG, PERIOD, client=FakeCRM(), now=NOW)
    assert 'attribution' not in result and len(render(result)) == 9


def test_extended_cli_plan_is_network_free_and_does_not_load_env(tmp_path, capsys):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
    from acc003_4_crm_data_quality import main
    assert main(['--plan', '--attribution-quality', '--date-from', '2025-04-01', '--date-to', '2025-04-28',
                 '--comparison-date', '2025-04-15', '--link-control-limit', '3'], root=tmp_path) == 0
    output = capsys.readouterr().out
    assert 'PLAN_ONLY' in output and 'link_control_extra_queries_up_to' in output
    assert not list(tmp_path.iterdir())


def test_comparison_boundary_outside_period_is_rejected_without_requests():
    crm = FakeCRM()
    with pytest.raises(Exception, match='INVALID_COMPARISON_DATE'):
        collect_quality(CONFIG, PERIOD, client=crm, now=NOW,
                        attribution=AttributionOptions(comparison_date='2020-01-01'))
    assert not crm.calls
