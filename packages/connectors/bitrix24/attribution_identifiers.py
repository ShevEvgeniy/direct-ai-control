"""Exact, in-memory identifier diagnostics. No values or hashes in public output."""
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
import math
import re

from .quality_identifiers import CLIENT, ROISTAT, UTM, cell, code, yclid_cell
from .quality_period import parse_time

FORMATS = ('MISSING_FIELD', 'EMPTY', 'DIGITS_ONLY', 'TOO_SHORT', 'TOO_LONG',
    'LEADING_TRAILING_WHITESPACE', 'DECIMAL_FORMAT', 'SCIENTIFIC_NOTATION', 'MULTIPLE_VALUES',
    'NON_NUMERIC', 'BOOLEAN_VALUE', 'FLOAT_PRECISION_RISK', 'ZEROS_ONLY', 'PLACEHOLDER_LITERAL',
    'TEMPLATE_UNRESOLVED', 'POSSIBLE_OTHER_IDENTIFIER', 'UNKNOWN_FORMAT')
FREQUENCY_BINS = ((1, 1, '1'), (2, 2, '2'), (3, 5, '3-5'), (6, 10, '6-10'),
                  (11, 20, '11-20'), (21, 50, '21-50'), (51, 100, '51-100'), (101, math.inf, '>100'))
TECHNICAL = frozenset(('BOOLEAN_VALUE', 'FLOAT_PRECISION_RISK', 'ZEROS_ONLY',
                       'PLACEHOLDER_LITERAL', 'TEMPLATE_UNRESOLVED'))


@dataclass(frozen=True)
class Identifier:
    category: str
    filled: bool
    acceptable: bool
    suspicious: bool
    keys: frozenset = field(default_factory=frozenset, repr=False)
    accepted_values: tuple = field(default=(), repr=False)
    validation: str = 'UNKNOWN'


def scalar(value, *, minimum=6, maximum=25):
    if value is None or value == '':
        return 'EMPTY', None, None
    if isinstance(value, bool):
        return 'BOOLEAN_VALUE', ('BOOLEAN', value), None
    if isinstance(value, float):
        # Already a float on input: index its binary representation, never treat it as an ID.
        return 'FLOAT_PRECISION_RISK', ('FLOAT', value.hex()), None
    if not isinstance(value, (str, int)):
        return 'UNKNOWN_FORMAT', None, None
    exact = str(value)
    key = ('TEXT', exact)
    if not exact.strip():
        return 'EMPTY', key, None
    text = exact.strip()
    if re.fullmatch(r'(?:\$?\{\{?[^{}]+\}\}?|%[A-Za-z_][\w.]*%|\[\[[^\[\]]+\]\])', text):
        return 'TEMPLATE_UNRESOLVED', key, None
    if text.casefold() in ('null', 'undefined', 'none', 'false', 'true', '-', 'n/a', 'nan'):
        return 'PLACEHOLDER_LITERAL', key, None
    if exact != text:
        return 'LEADING_TRAILING_WHITESPACE', key, None
    if re.fullmatch(r'0+', text):
        return 'ZEROS_ONLY', key, None
    if re.fullmatch(r'[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)[eE][+-]?[0-9]+', text):
        return 'SCIENTIFIC_NOTATION', key, None
    if re.fullmatch(r'[+-]?(?:[0-9]+\.[0-9]*|\.[0-9]+)', text):
        return 'DECIMAL_FORMAT', key, None
    if re.fullmatch(r'[0-9]+', text):
        if len(text) < minimum:
            return 'TOO_SHORT', key, None
        if len(text) > maximum:
            return 'TOO_LONG', key, None
        return 'DIGITS_ONLY', key, exact
    if re.fullmatch(r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}', text) or re.match(r'(?i)(?:yclid|roistat|visit_id)[:=_-]', text):
        return 'POSSIBLE_OTHER_IDENTIFIER', key, None
    return 'NON_NUMERIC', key, None


def classify_identifier(row, name=CLIENT, *, minimum=6, maximum=25):
    if name not in row:
        return Identifier('MISSING_FIELD', False, False, False)
    raw = row[name]
    items = raw if isinstance(raw, list) else [raw]
    parsed = [scalar(item.get('VALUE') if isinstance(item, dict) and 'VALUE' in item else item,
                     minimum=minimum, maximum=maximum) for item in items]
    if not parsed:
        parsed = [('EMPTY', None, None)]
    nonempty = [item for item in parsed if item[0] != 'EMPTY']
    category = 'MULTIPLE_VALUES' if len(nonempty) > 1 else (nonempty or parsed)[0][0]
    keys = frozenset(item[1] for item in nonempty if item[1] is not None)
    acceptable = category == 'DIGITS_ONLY'
    return Identifier(category, bool(nonempty), acceptable,
                      category not in ('DIGITS_ONLY', 'EMPTY', 'MISSING_FIELD'), keys,
                      tuple(item[2] for item in nonempty if item[2] is not None) if acceptable else ())


def identifier_states(rows, yclid_fields=()):
    states = {CLIENT: [], ROISTAT: [], 'YCLID': []}
    for row in rows:
        states[CLIENT].append(classify_identifier(row))
        states[ROISTAT].append(classify_identifier(row, ROISTAT, minimum=1))
        observed = yclid_cell(row, yclid_fields)
        if observed.values:
            states['YCLID'].append(classify_identifier({'YCLID': list(observed.values)}, 'YCLID', maximum=30))
        else:
            states['YCLID'].append(Identifier('EMPTY' if observed.known else 'MISSING_FIELD', False, False, False))
    return states


def percent(count, total):
    return round(100 * count / total, 2) if total else None


def indexes_for(rows, period, business):
    groups = {k: defaultdict(list) for k in ('day', 'week', 'source', 'business')}
    for i, row in enumerate(rows):
        created = parse_time(row.get('DATE_CREATE'))
        groups['day'][created.astimezone(period.start.tzinfo).date().isoformat() if created else 'UNKNOWN_DATE'].append(i)
        groups['week'][period.week_for(row.get('DATE_CREATE'))].append(i)
        groups['source'][code(row.get('SOURCE_ID'), 'UNKNOWN')].append(i)
        groups['business'][business[i]['business_direction']['value']].append(i)
    day = period.start.date()
    while day < period.end.date():
        groups['day'][day.isoformat()]
        day += timedelta(days=1)
    for week in period.weeks(): groups['week'][week['week']]
    return groups


def format_summary(states, rows, indexes, converted_code):
    result = []
    for category in FORMATS:
        selected = [i for i in indexes if states[i].category == category]
        frequencies = Counter(key for i in selected for key in states[i].keys)
        unindexable = sum(states[i].filled and not states[i].keys for i in selected)
        result.append({'category': category, 'records': len(selected), 'percent': percent(len(selected), len(indexes)),
                       'unique_values': None if unindexable else len(frequencies),
                       'max_frequency': None if unindexable else max(frequencies.values(), default=0),
                       'unindexable_records': unindexable,
                       'converted_records': sum(rows[i].get('STATUS_ID') == converted_code for i in selected),
                       'confirmed_validity': 'UNKNOWN'})
    return result


def frequency_summary(states, rows, converted_code):
    occurrences = defaultdict(set)
    for i, state in enumerate(states):
        for key in state.keys:
            occurrences[key].add(i)
    filled = sum(state.filled for state in states)
    result = []
    for lower, upper, label in FREQUENCY_BINS:
        values = [indexes for indexes in occurrences.values() if lower <= len(indexes) <= upper]
        indexes = set().union(*values) if values else set()
        result.append({'frequency': label, 'unique_values': len(values), 'leads': len(indexes),
            'percent_all_leads': percent(len(indexes), len(rows)), 'percent_filled_leads': percent(len(indexes), filled),
            'max_frequency': max((len(v) for v in values), default=0),
            'suspicious_leads': sum(states[i].suspicious for i in indexes),
            'suspicious_and_repeated': sum(states[i].suspicious for i in indexes) if lower >= 2 else 0,
            'converted_leads': sum(rows[i].get('STATUS_ID') == converted_code for i in indexes)})
    repeated = [indexes for indexes in occurrences.values() if len(indexes) > 1]
    affected = set().union(*repeated) if repeated else set()
    return {'bins': result, 'unique_values': len(occurrences), 'filled_leads': filled,
            'repeated_unique_values': len(repeated), 'records_with_repeated_values': len(affected),
            'occurrences_beyond_first': sum(len(v) - 1 for v in occurrences.values()),
            'max_frequency': max((len(v) for v in occurrences.values()), default=0),
            'suspicious_and_repeated_records': sum(states[i].suspicious for i in affected),
            'unindexable_records': sum(s.filled and not s.keys for s in states),
            'bin_membership': 'A_MULTIVALUE_LEAD_CAN_APPEAR_IN_MULTIPLE_BINS'}


def coverage_summary(rows, states, indexes, converted_code):
    c, r, y = (states[k] for k in (CLIENT, ROISTAT, 'YCLID'))
    counts = {'clientid_filled': sum(c[i].filled for i in indexes),
              'clientid_acceptable': sum(c[i].acceptable for i in indexes),
              'clientid_suspicious': sum(c[i].suspicious for i in indexes),
              'clientid_empty': sum(c[i].category == 'EMPTY' for i in indexes),
              'clientid_missing': sum(c[i].category == 'MISSING_FIELD' for i in indexes),
              'clientid_technical': sum(c[i].category in TECHNICAL for i in indexes),
              'roistat_filled': sum(r[i].filled for i in indexes), 'yclid_filled': sum(y[i].filled for i in indexes),
              'acceptable_clientid_or_yclid': sum(c[i].acceptable or y[i].acceptable for i in indexes),
              'utm': sum(any(cell(rows[i], k).state is True for k in UTM) for i in indexes),
              'converted': sum(rows[i].get('STATUS_ID') == converted_code for i in indexes)}
    frequencies = Counter(key for state in c for key in state.keys)
    local_frequencies = Counter(key for i in indexes for key in c[i].keys)
    counts['clientid_repeated_records'] = sum(any(frequencies[k] > 1 for k in c[i].keys) for i in indexes)
    counts['clientid_repeated_within_group'] = sum(any(local_frequencies[k] > 1 for k in c[i].keys) for i in indexes)
    return {'records': len(indexes), 'counts': counts,
            'percent': {key: percent(value, len(indexes)) for key, value in counts.items()}}


def analyze_identifiers(rows, period, classifications, *, converted_code='CONVERTED', comparison_date=None, yclid_fields=()):
    states = identifier_states(rows, yclid_fields)
    groups = indexes_for(rows, period, classifications)
    all_indexes = list(range(len(rows)))
    formats = [{'dimension': 'all', 'group': 'ALL', **entry} for entry in format_summary(states[CLIENT], rows, all_indexes, converted_code)]
    for dimension, buckets in groups.items():
        for key, indexes in sorted(buckets.items()):
            formats.extend({'dimension': dimension, 'group': key, **entry} for entry in
                           format_summary(states[CLIENT], rows, indexes, converted_code) if entry['records'])
    daily = []
    for dimension in ('day', 'week'):
        for key, indexes in sorted(groups[dimension].items()):
            daily.append({'dimension': dimension, 'group': key,
                          **coverage_summary(rows, states, indexes, converted_code)})
    modified, modified_dates, timestamps = [], defaultdict(list), Counter()
    unknown_modified = earlier_modified = 0
    for i, row in enumerate(rows):
        created, changed = parse_time(row.get('DATE_CREATE')), parse_time(row.get('DATE_MODIFY'))
        if changed is None:
            unknown_modified += 1
            continue
        timestamps[changed] += 1
        modified_dates[changed.astimezone(period.start.tzinfo).date().isoformat()].append(i)
        if created and changed > created:
            modified.append(i)
        if created and changed < created:
            earlier_modified += 1
    modification = {'records_modified_after_creation': len(modified), 'unknown_modify_date': unknown_modified,
        'modify_before_creation': earlier_modified, 'distinct_modify_timestamps': len(timestamps),
        'shared_modify_timestamp_groups': sum(n > 1 for n in timestamps.values()),
        'records_at_shared_modify_timestamps': sum(n for n in timestamps.values() if n > 1),
        'max_records_at_one_modify_timestamp': max(timestamps.values(), default=0),
        'by_modify_day': {key: coverage_summary(rows, states, indexes, converted_code) for key, indexes in sorted(modified_dates.items())},
        'interpretation': 'DATE_MODIFY_DOES_NOT_IDENTIFY_THE_CHANGED_FIELD'}
    comparison = {'status': 'NOT_CONFIGURED'}
    if comparison_date:
        boundary = date.fromisoformat(comparison_date)
        before, after, unknown = [], [], []
        for i, row in enumerate(rows):
            created = parse_time(row.get('DATE_CREATE'))
            if created is None:
                unknown.append(i)
            elif created.astimezone(period.start.tzinfo).date() < boundary:
                before.append(i)
            else:
                after.append(i)
        left, right = (coverage_summary(rows, states, part, converted_code) for part in (before, after))
        comparison = {'status': 'CALCULATED', 'boundary': comparison_date, 'before': left, 'after': right,
            'unknown_date_records': len(unknown),
            'delta_percentage_points': {key: round(100 * right['counts'][key] / right['records'] - 100 * left['counts'][key] / left['records'], 2)
                if right['records'] and left['records'] else None for key in left['counts']},
            'causality': 'NOT_ESTABLISHED'}
    result = {'formats': formats, 'frequency': {key: frequency_summary(value, rows, converted_code) for key, value in states.items()},
              'daily_weekly': daily, 'overall': coverage_summary(rows, states, all_indexes, converted_code),
              'modification': modification, 'comparison': comparison,
              'confirmed_identifier_validity': 'UNKNOWN'}
    return result, states
