import json

from packages.connectors.bitrix24.quality_identifiers import CLIENT, ROISTAT, UTM, analyze_identifiers, cell
from packages.connectors.bitrix24.quality_period import Period

PERIOD = Period.build('2026-11-17', '2026-12-14')


def row(**extra):
    return {CLIENT: '', ROISTAT: '', 'YCLID': '', **{k: '' for k in UTM},
            'DATE_CREATE': '2026-11-18T00:00:00+03:00', 'SOURCE_ID': 'CUSTOM', 'STATUS_ID': 'NEW', **extra}


def test_intersection_roistat_only_and_none_remain_separate():
    data = [row(**{CLIENT: '111111111111111111', 'YCLID': '222222222222222222'}),
            row(**{ROISTAT: '333333333333333333'}), row()]
    fields = {key: {} for key in data[0]}
    result = analyze_identifiers(data, fields, PERIOD, yclid_fields=('YCLID',))
    all_rows = result['coverage']['all']
    assert all_rows['clientid_and_yclid']['count'] == 1
    assert all_rows['clientid_or_yclid']['count'] == 1
    assert all_rows['roistat_only']['count'] == 1
    assert all_rows['none_of_three']['count'] == 1
    assert all_rows['assessment_unavailable']['count'] == 0
    assert '111111111111111111' not in json.dumps(result)


def test_unknown_fields_never_become_empty_or_other_channel():
    result = analyze_identifiers([{'SOURCE_ID': 'UNLISTED'}], {}, PERIOD)
    metrics = {item['field']: item for item in result['identifiers']}
    assert metrics[CLIENT]['available'] is False
    assert metrics[CLIENT]['unknown'] == 1 and metrics[CLIENT]['empty'] == 0
    assert result['coverage']['all']['none_of_three']['unknown'] == 1
    assert result['coverage']['channel']['UNCLASSIFIED']['records'] == 1
    assert result['coverage']['channel']['OTHER']['records'] == 0
    assert result['unknown_source_codes'] == ['UNLISTED']


def test_exact_strings_conflicts_and_repeats():
    data = [row(**{CLIENT: ['00012345678901234567890', '777777777777777777']}),
            row(**{CLIENT: '00012345678901234567890'})]
    result = analyze_identifiers(data, {CLIENT: {}}, PERIOD, {'CUSTOM': 'MANUAL'}, yclid_fields=('YCLID',))
    metric = next(m for m in result['identifiers'] if m['field'] == CLIENT)
    assert metric['unique_values'] == 2 and metric['repeated_values'] == 1
    assert metric['conflicting_records'] == 1
    assert cell(data[0], CLIENT, 'clientid').values == frozenset(data[0][CLIENT])
    assert result['coverage']['channel']['MANUAL']['records'] == 2


def test_float_is_unknown_and_suspicious_not_stringified():
    result = cell({CLIENT: 1.234567890123456e19}, CLIENT, 'clientid')
    assert result.suspicious and not result.known and not result.values


def test_bad_syntax_is_distinct_from_empty():
    result = analyze_identifiers([row(**{CLIENT: 'not-a-client'})], {CLIENT: {}}, PERIOD, yclid_fields=('YCLID',))
    metric = next(m for m in result['identifiers'] if m['field'] == CLIENT)
    assert metric['filled'] == metric['suspicious_records'] == 1 and metric['empty'] == 0


def test_group_matrix_counts_match_and_weeks_are_explicit():
    result = analyze_identifiers([row(), row(SOURCE_ID='EMAIL')], {}, PERIOD,
                                 {'EMAIL': 'EMAIL'}, ('EMAIL',), ('YCLID',))
    for dimension in ('source', 'channel', 'week', 'status'):
        assert sum(group['records'] for group in result['coverage'][dimension].values()) == 2
    assert len(result['coverage']['week']) == 4


def test_labeled_yclid_is_not_truncated_and_json_like_text_is_supported():
    overlong = '8' * 40
    data = row(YCLID='', COMMENTS='{"yclid":"' + overlong + '"}')
    result = analyze_identifiers([data], {'YCLID': {}, 'COMMENTS': {}}, PERIOD, yclid_fields=('YCLID',))
    metric = next(m for m in result['identifiers'] if m['field'] == 'YCLID')
    assert metric['filled'] == 1 and metric['suspicious_records'] == 1


def test_unavailable_metadata_is_unknown_not_proven_field_absence():
    result = analyze_identifiers([{}], {}, PERIOD, metadata_available=False)
    metric = next(m for m in result['identifiers'] if m['field'] == CLIENT)
    assert metric['available'] is None and metric['unknown'] == 1
