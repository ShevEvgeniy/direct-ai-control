"""All values are synthetic format fixtures, never copied from CRM."""
from datetime import datetime, timezone
import json
import pytest

from packages.connectors.bitrix24.attribution_identifiers import classify_identifier, analyze_identifiers
from packages.connectors.bitrix24.quality_identifiers import CLIENT, ROISTAT
from packages.connectors.bitrix24.quality_period import Period

PERIOD = Period.build('2025-04-01', '2025-04-28')


@pytest.mark.parametrize('row,category', [({}, 'MISSING_FIELD'), ({CLIENT: ''}, 'EMPTY'),
    ({CLIENT: None}, 'EMPTY'), ({CLIENT: '01234567890123456789'}, 'DIGITS_ONLY'),
    ({CLIENT: '123'}, 'TOO_SHORT'), ({CLIENT: '1' * 30}, 'TOO_LONG'),
    ({CLIENT: ' 123456789 '}, 'LEADING_TRAILING_WHITESPACE'), ({CLIENT: '123456.0'}, 'DECIMAL_FORMAT'),
    ({CLIENT: '1.23e18'}, 'SCIENTIFIC_NOTATION'), ({CLIENT: ['1234567', '7654321']}, 'MULTIPLE_VALUES'),
    ({CLIENT: 'synthetic-not-numeric'}, 'NON_NUMERIC'), ({CLIENT: False}, 'BOOLEAN_VALUE'),
    ({CLIENT: 1.234567890123456e18}, 'FLOAT_PRECISION_RISK'), ({CLIENT: '000000'}, 'ZEROS_ONLY'),
    ({CLIENT: 'undefined'}, 'PLACEHOLDER_LITERAL'), ({CLIENT: '{metrikaClientId}'}, 'TEMPLATE_UNRESOLVED'),
    ({CLIENT: 'roistat:123456789'}, 'POSSIBLE_OTHER_IDENTIFIER'), ({CLIENT: object()}, 'UNKNOWN_FORMAT')])
def test_format_categories(row, category):
    state = classify_identifier(row)
    assert state.category == category
    assert state.validation == 'UNKNOWN'
    assert state.acceptable == (category == 'DIGITS_ONLY')


@pytest.mark.parametrize('value', ['{metrikaClientId}', '{ym_uid}', '{clientId}', '{{anotherVariable}}', '${future_variable}', '%UNRESOLVED%'])
def test_literal_templates_are_not_repaired(value):
    row = {CLIENT: value}
    state = classify_identifier(row)
    assert state.category == 'TEMPLATE_UNRESOLVED' and not state.accepted_values
    assert row[CLIENT] == value and value not in repr(state)


@pytest.mark.parametrize('value', ['null', 'undefined', 'None', 'false', '-'])
def test_placeholder_literals(value):
    assert classify_identifier({CLIENT: value}).category == 'PLACEHOLDER_LITERAL'


@pytest.mark.parametrize('value', ['0', 0, '00000000'])
def test_numeric_zero_is_not_accepted(value):
    assert classify_identifier({CLIENT: value}).category == 'ZEROS_ONLY'


def test_exact_values_leading_zeros_and_no_float_conversion():
    value = '00012345678901234567890'
    state = classify_identifier({CLIENT: value})
    assert state.accepted_values == (value,)
    assert value not in repr(state)


def classifications(n):
    return [{'business_direction': {'value': 'MIKIZOL' if i % 2 else 'TD_VZTM'}} for i in range(n)]


def test_dominant_technical_value_frequency_and_overlap_without_export():
    marker = '{metrikaClientId}'
    rows = [{'ID': str(i + 1), CLIENT: marker if i < 24 else str(800000000000000000 + i),
             ROISTAT: str(700000000000000000 + i), 'COMMENTS': '',
             'STATUS_ID': 'CONVERTED' if i % 3 == 0 else 'SYN_OPEN',
             'DATE_CREATE': '2025-04-02T00:00:00+03:00' if i < 20 else '2025-04-20T00:00:00+03:00',
             'DATE_MODIFY': '2025-05-01T00:00:00+03:00', 'SOURCE_ID': 'SYN_UNKNOWN'} for i in range(40)]
    result, _ = analyze_identifiers(rows, PERIOD, classifications(len(rows)), comparison_date='2025-04-15')
    frequency = result['frequency'][CLIENT]
    assert frequency['repeated_unique_values'] == 1
    assert frequency['records_with_repeated_values'] == frequency['suspicious_and_repeated_records'] == 24
    assert frequency['occurrences_beyond_first'] == 23
    assert next(b for b in frequency['bins'] if b['frequency'] == '21-50')['unique_values'] == 1
    assert result['modification']['records_modified_after_creation'] == 40
    assert result['modification']['max_records_at_one_modify_timestamp'] == 40
    assert result['comparison']['before']['records'] == result['comparison']['after']['records'] == 20
    assert result['comparison']['delta_percentage_points']['clientid_suspicious'] == -80
    output = json.dumps(result)
    assert marker not in output and rows[-1][CLIENT] not in output


def test_multivalue_frequency_counts_each_lead_once_per_value():
    rows = [{CLIENT: ['111111111', '111111111']}, {CLIENT: '111111111'}]
    result, _ = analyze_identifiers(rows, PERIOD, classifications(2))
    frequency = result['frequency'][CLIENT]
    assert frequency['repeated_unique_values'] == 1 and frequency['occurrences_beyond_first'] == 1
    assert frequency['records_with_repeated_values'] == 2


def test_comparison_uses_raw_numerators_before_rounding():
    rows = [{CLIENT: '123456789' if i in (0, 3) else '', 'DATE_CREATE':
             '2025-04-02T00:00:00+03:00' if i < 3 else '2025-04-20T00:00:00+03:00'} for i in range(9)]
    result, _ = analyze_identifiers(rows, PERIOD, classifications(9), comparison_date='2025-04-15')
    assert result['comparison']['delta_percentage_points']['clientid_filled'] == -16.67
    days = [r for r in result['daily_weekly'] if r['dimension'] == 'day']
    assert len(days) == 28
