"""End-to-end fake CRM. All records, identifiers and private markers are synthetic."""
import copy
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

import pytest

from packages.connectors.bitrix24.client import APIError
from packages.connectors.bitrix24.config import Config, ConfigError
from packages.connectors.bitrix24.quality import QualityOptions, collect_quality, estimate_requests
from packages.connectors.bitrix24.quality_identifiers import CLIENT, ROISTAT, UTM
from packages.connectors.bitrix24.quality_period import Period, parse_time
from packages.connectors.bitrix24.quality_reports import PREFIX, render, save_quality

PERIOD = Period.build('2026-11-17', '2026-12-14')
NOW = datetime(2026, 12, 16, 12, tzinfo=timezone.utc)
CONFIG = Config(webhook='https://bitrix.vztm.ru/rest/51/test/', enabled=True)
PRIVATE = ('SYNTHETIC_PERSON_MARKER', 'fixture@example.invalid', '+70000000000',
           '88888888888888888888', '99999999999999999999', 'SYNTHETIC_PRIVATE_TOKEN')


class FakeCRM:
    def __init__(self):
        self.calls = []
        self.fail_method = None
        self.leads = [{'ID': str(i), 'DATE_CREATE': stamp, 'STATUS_ID': 'Q' if i == 1 else 'NEW',
                       'SOURCE_ID': 'EMAIL' if i < 3 else 'UNLISTED',
                       CLIENT: PRIVATE[3] if i < 3 else '', ROISTAT: '77777777777777777777' if i == 3 else '',
                       'YCLID': PRIVATE[4] if i == 1 else '',
                       'TRACKING_SOURCE_ID': 'SYNTHETIC_TRACKING', **{k: 'synthetic-utm' for k in UTM},
                       'COMMENTS': ' '.join(PRIVATE[:3]), 'TITLE': PRIVATE[0]}
                      for i, stamp in enumerate(('2026-11-17T00:00:00+03:00',
                          '2026-11-24T00:00:00+03:00', '2026-12-01T00:00:00+03:00',
                          '2026-12-08T00:00:00+03:00'), 1)]
        self.leads.append({'ID': '900', 'DATE_CREATE': '2026-10-01T00:00:00+03:00', 'SOURCE_ID': 'PHONE'})
        self.deals = [{'ID': '101', 'LEAD_ID': '1', 'DATE_CREATE': '2026-12-01T00:00:00+03:00'},
                      {'ID': '102', 'LEAD_ID': '1', 'DATE_CREATE': '2026-12-15T01:00:00+03:00'},
                      {'ID': '103', 'LEAD_ID': '2', 'DATE_CREATE': '2026-12-01T00:00:00+03:00'},
                      {'ID': '104', 'LEAD_ID': '900', 'DATE_CREATE': '2026-12-01T00:00:00+03:00'},
                      {'ID': '105', 'LEAD_ID': '', 'DATE_CREATE': '2026-12-01T00:00:00+03:00'}]
        self.histories = {r['ID']: [{'ID': '1', 'TYPE_ID': 1, 'OWNER_ID': r['ID'],
                                   'STATUS_ID': 'NEW', 'CREATED_TIME': r['DATE_CREATE']}]
                          for r in self.leads}
        self.histories['1'] += [{'ID': str(i), 'TYPE_ID': 2, 'OWNER_ID': '1', 'STATUS_ID': status,
                                'CREATED_TIME': f'2026-11-17T0{i - 1}:00:00+03:00'}
                               for i, status in ((2, 'Q'), (3, 'NEW'), (4, 'Q'))]
        self.statuses = {'STATUS': [{'ID': '1', 'STATUS_ID': 'NEW', 'NAME': 'Не обработан'},
                                   {'ID': '2', 'STATUS_ID': 'Q', 'NAME': 'Квалификация', 'SEMANTICS': 'S'}],
                         'SOURCE': [{'ID': '1', 'STATUS_ID': 'EMAIL', 'NAME': PRIVATE[0]},
                                    {'ID': '2', 'STATUS_ID': 'PHONE', 'NAME': 'Phone'}],
                         'DEAL_STAGE': [{'ID': '1', 'STATUS_ID': 'WON', 'NAME': 'Успешно',
                                         'EXTRA': {'SEMANTICS': 'success'}}],
                         'DEAL_STAGE_4': [{'ID': '2', 'STATUS_ID': 'C4:NEW', 'NAME': PRIVATE[1]}]}

    def call(self, method, params=None):
        params = params or {}
        self.calls.append((method, copy.deepcopy(params)))
        if method == self.fail_method:
            raise APIError('ACCESS_DENIED')
        if method in ('profile', 'scope'):
            return {'result': {'private': PRIVATE[5]}}
        if method.endswith('.fields'):
            rows = self.leads if method == 'crm.lead.fields' else self.deals
            return {'result': {key: {'type': 'string', 'title': PRIVATE[0]} for row in rows for key in row}}
        if method == 'crm.category.list':
            rows, result_key = [{'id': 0, 'name': PRIVATE[1]}, {'id': 4, 'name': PRIVATE[0]}], 'categories'
        elif method == 'crm.status.list':
            rows, result_key = self.statuses.get(params['filter']['ENTITY_ID'], []), None
        elif method == 'crm.stagehistory.list':
            rows, result_key = self.histories.get(str(params['filter']['OWNER_ID']), []), 'items'
        else:
            rows, result_key = self.leads if method == 'crm.lead.list' else self.deals, None
            for key, value in params.get('filter', {}).items():
                if key in ('ID', '@ID', 'LEAD_ID'):
                    rows = [row for row in rows if str(row.get(key.lstrip('@'))) in {str(item) for item in value}]
                else:
                    rows = [row for row in rows if self.date_matches(row.get('DATE_CREATE'), key, value)]
        start = params.get('start', 0)
        page = copy.deepcopy(rows[start:start + 50])
        response = {'result': {result_key: page} if result_key else page, 'total': len(rows)}
        if start + 50 < len(rows):
            response['next'] = start + 50
        return response

    @staticmethod
    def date_matches(raw, key, boundary):
        value, date = parse_time(raw), parse_time(boundary)
        return {'>=DATE_CREATE': value >= date, '<DATE_CREATE': value < date,
                '<=DATE_CREATE': value <= date}[key]


def collect(client=None, **kwargs):
    return collect_quality(CONFIG, PERIOD, QualityOptions(**kwargs), client=client or FakeCRM(), now=NOW)


def test_two_cohorts_are_actually_linked_and_history_is_complete():
    crm = FakeCRM()
    result = collect(crm, history_mode='full', target_statuses=('Q',))
    assert result['status'] == 'COMPLETE'
    a, b = result['lead_deal_links']['cohort_a'], result['lead_deal_links']['cohort_b']
    assert (a['leads'], a['linked_deals_observed']) == (4, 3)
    assert (a['leads_without_observed_deals'], a['leads_with_one_observed_deal'], a['leads_with_multiple_observed_deals']) == (2, 1, 1)
    assert (b['deals'], b['deals_with_lead_id'], b['deals_without_lead_id']) == (4, 3, 1)
    assert b['deals_linked_to_leads_outside_period'] == 1
    assert b['source_distribution']['PHONE'] == 1
    assert result['history']['repeated_target_entry_leads'] == 1
    assert result['field_counts']['deal'] == 3
    assert result['unknown_source_codes'] == ['UNLISTED']
    assert all(name not in ('crm.lead.add', 'crm.deal.update') for name, _ in crm.calls)
    assert all('start' not in params for method, params in crm.calls if method == 'crm.category.list')


def test_small_sample_does_not_truncate_dictionary():
    crm = FakeCRM()
    crm.statuses['SOURCE'] = [{'ID': str(i), 'STATUS_ID': 'S' + str(i), 'NAME': PRIVATE[0]} for i in range(120)]
    result = collect(crm, lead_limit=1, deal_limit=1, history_mode='off')
    assert result['status'] == 'PARTIAL'
    assert result['pagination']['leads']['truncated_by_limit']
    assert result['pagination']['lead_sources']['pagination_complete']
    assert len(result['dictionaries']['lead_sources']) == 120


def test_missing_history_and_denied_method_do_not_stop_other_checks():
    crm = FakeCRM()
    crm.fail_method = 'scope'
    crm.histories['2'] = []
    result = collect(crm, history_mode='full')
    assert result['status'] == 'PARTIAL'
    assert result['methods']['scope']['error'] == 'ACCESS_DENIED'
    assert result['history']['missing_history'] == 1
    assert result['pagination']['period_deals']['pagination_complete']


def test_budget_exhaustion_is_partial_without_infinite_pagination():
    crm = FakeCRM()
    result = collect(crm, max_requests=3, history_mode='off')
    assert result['status'] == 'PARTIAL'
    assert len(crm.calls) == 3
    assert any(v.get('error') == 'QUERY_BUDGET_EXCEEDED' for v in result['pagination'].values())


def test_wrong_history_owner_is_rejected():
    crm = FakeCRM()
    crm.histories['1'][0]['OWNER_ID'] = '900'
    result = collect(crm, history_mode='full')
    assert result['status'] == 'PARTIAL'
    assert result['data_quality']['history_wrong_owner'] == 1
    assert not result['history']['complete_for_cohort']


def test_aggregate_artifacts_have_no_personal_text_or_identifier_values(tmp_path):
    result = collect(history_mode='full', target_statuses=('Q',))
    files = render(result)
    combined = '\n'.join(files.values())
    for secret in (*PRIVATE, '77777777777777777777', CONFIG.webhook):
        assert secret not in combined
    directory = save_quality(result, tmp_path)
    assert len(list(directory.iterdir())) == 9
    assert directory.parent == tmp_path / 'reports' / PREFIX
    assert not (tmp_path / 'config').exists()
    assert not (tmp_path / 'database').exists()
    with pytest.raises(FileExistsError):
        save_quality(result, tmp_path)
    assert json.loads((directory / (PREFIX + '-summary.json')).read_text(encoding='utf-8')) == result


def test_legacy_files_are_not_overwritten(tmp_path):
    legacy = tmp_path / 'reports/ACC-003.1-summary.json'
    legacy.parent.mkdir()
    legacy.write_text('synthetic previous run', encoding='utf-8')
    save_quality(collect(history_mode='off'), tmp_path)
    assert legacy.read_text(encoding='utf-8') == 'synthetic previous run'


def test_period_and_limits_apply_to_queries_without_editing_config():
    crm = FakeCRM()
    collect(crm, lead_limit=2, deal_limit=3, history_mode='off')
    period_filters = [p['filter'] for method, p in crm.calls if method in ('crm.lead.list', 'crm.deal.list') and '>=DATE_CREATE' in p.get('filter', {})]
    assert period_filters and all(f == PERIOD.crm_filter() for f in period_filters)
    assert CONFIG.max_records == 5000


def test_cli_plan_does_not_read_live_configuration_or_use_network(capsys):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
    from acc003_4_crm_data_quality import main
    assert main(['--plan', '--date-from', '2026-11-17', '--date-to', '2026-12-14']) == 0
    assert 'PLAN_ONLY' in capsys.readouterr().out


@pytest.mark.parametrize('options', [{'source_mapping': {'EMAIL': 'FAKE'}}, {'lead_limit': 0},
                                    {'target_statuses': ('not a code',)}, {'max_requests': 0}])
def test_invalid_options_are_rejected(options):
    with pytest.raises(ConfigError):
        QualityOptions(**options)


def test_request_estimate_distinguishes_sample_full_and_hard_budget():
    limited = estimate_requests(300, 800, QualityOptions())
    full = estimate_requests(300, 800, QualityOptions(history_mode='full'))
    assert full['requests_without_retries_upper_estimate'] - limited['requests_without_retries_upper_estimate'] == 290
    assert full['history_leads'] == 300 and full['hard_http_attempt_budget'] == 500


def test_missing_credentials_cannot_connect():
    class Never:
        def call(self, *args): raise AssertionError('unexpected request')
    result = collect_quality(Config(), PERIOD, client=Never(), now=NOW)
    assert result['status'] == 'WAITING_FOR_CREDENTIALS'


def test_executing_cli_uses_mock_and_only_temp_outputs(tmp_path, monkeypatch, capsys):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
    import acc003_4_crm_data_quality as cli
    config = tmp_path / 'config/.env'
    config.parent.mkdir()
    config.write_text('BITRIX24_WEBHOOK_URL=https://bitrix.vztm.ru/rest/51/test/\nBITRIX24_ENABLED=true\n', encoding='utf-8')
    result = collect(history_mode='full')
    monkeypatch.setattr(cli, 'collect_quality', lambda *args, **kwargs: result)
    assert cli.main(['--execute', '--date-from', '2026-11-17', '--date-to', '2026-12-14',
                     '--max-records', '100', '--history-mode', 'full'], root=tmp_path) == 0
    assert 'EXECUTE' in capsys.readouterr().out
    assert len(list((tmp_path / 'reports' / PREFIX / result['run_id']).iterdir())) == 9


def test_incomplete_references_are_not_treated_as_outside_period():
    crm = FakeCRM()
    crm.leads = [row for row in crm.leads if row['ID'] != '900']
    result = collect(crm, history_mode='full')
    b = result['lead_deal_links']['cohort_b']
    assert b['deals_with_unresolved_lead_period'] == 1
    assert b['deals_linked_to_leads_outside_period'] == 0
    assert not b['complete']
    assert result['status'] == 'PARTIAL'


def test_missing_target_code_is_reported_without_inference():
    result = collect(history_mode='full', target_statuses=('MISSING_TARGET',))
    assert result['status'] == 'PARTIAL'
    assert result['target_statuses_missing_from_dictionary'] == ['MISSING_TARGET']


def test_report_run_id_cannot_escape_output_root(tmp_path):
    result = collect(history_mode='off')
    result['run_id'] = '../unsafe'
    with pytest.raises(ValueError, match='INVALID_RUN_ID'):
        save_quality(result, tmp_path)


def test_partial_history_limit_is_exposed():
    result = collect(history_mode='full', history_record_limit=1, target_statuses=('Q',))
    assert result['status'] == 'PARTIAL'
    assert result['pagination']['history_sample_1']['truncated_by_limit']
    assert result['history']['incomplete_history'] == 1


def test_sample_history_cannot_claim_full_cohort_complete():
    result = collect(history_leads=1)
    assert result['status'] == 'PARTIAL'
    assert result['history']['unchecked_leads'] == 3
