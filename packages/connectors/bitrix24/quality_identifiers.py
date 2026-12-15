"""Three-valued coverage and exact identifiers; values never leave this module."""
from collections import Counter, defaultdict
from dataclasses import dataclass
import re

CLIENT = 'UF_CRM_LEAD_YM_UID'
ROISTAT = 'UF_CRM_1715167456186'
UTM = ('UTM_SOURCE', 'UTM_MEDIUM', 'UTM_CAMPAIGN', 'UTM_CONTENT', 'UTM_TERM')
FIELDS = (CLIENT, ROISTAT, 'YCLID', *UTM, 'SOURCE_ID', 'TRACKING_SOURCE_ID')
CHANNELS = frozenset(('EMAIL', 'PHONE', 'WEB_FORM', 'MESSENGER', 'MANUAL', 'OTHER', 'UNCLASSIFIED'))
MATRIX = ('clientid', 'yclid', 'clientid_and_yclid', 'clientid_or_yclid', 'roistat_only',
          'none_of_three', 'utm', 'assessment_unavailable')


def code(value, fallback='UNKNOWN'):
    if isinstance(value, (str, int)) and not isinstance(value, bool):
        text = str(value)
        if re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_:.-]{0,79}', text):
            return text
    return fallback


def tri_or(*values):
    return True if True in values else (None if None in values else False)


def tri_and(*values):
    return False if False in values else (None if None in values else True)


def tri_not(value):
    return None if value is None else not value


@dataclass(frozen=True)
class Cell:
    known: bool
    values: frozenset
    suspicious: bool = False
    conflict: bool = False

    @property
    def state(self):
        return bool(self.values) if self.known else (True if self.values else None)


def cell(row, field, kind=None):
    if field not in row:
        return Cell(False, frozenset())
    pending = row[field] if isinstance(row[field], list) else [row[field]]
    values, suspicious, unknown = set(), False, False
    for value in pending:
        if isinstance(value, dict) and 'VALUE' in value:
            value = value['VALUE']
        if value is None or value == '':
            continue
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            # A float has already lost its exact original digits. Do not stringify it.
            suspicious, unknown = True, True
            continue
        exact = str(value)
        if not exact.strip():
            continue
        values.add(exact)
        pattern = {'clientid': r'[0-9]{6,25}', 'yclid': r'[0-9]{6,30}',
                   'roistat': r'[0-9]{1,25}', 'code': r'[A-Za-z0-9_][A-Za-z0-9_:.-]{0,79}'}.get(kind)
        suspicious |= bool(pattern and not re.fullmatch(pattern, exact))
        suspicious |= len(exact) > 2048 or any(ord(c) < 32 for c in exact)
    return Cell(not unknown, frozenset(values), suspicious, len(values) > 1)


def yclid_cell(row, yclid_fields):
    cells = [cell(row, field, 'yclid') for field in yclid_fields]
    texts = [row[key] for key in ('COMMENTS', 'SOURCE_DESCRIPTION') if key in row]
    values = set().union(*(c.values for c in cells)) if cells else set()
    for text in texts:
        if isinstance(text, str):
            values.update(labeled_values(text, 'yclid'))
    # No candidate field or observed text means unknown, never a confirmed empty.
    known = (bool(cells) and all(c.known for c in cells)) or (
        bool(texts) and not cells and all(t is None or isinstance(t, str) for t in texts))
    return Cell(known, frozenset(values), any(c.suspicious for c in cells) or
                any(not re.fullmatch(r'[0-9]{6,30}', value) for value in values), len(values) > 1)


def labeled_values(text, name):
    labels = {'ym_uid': r'ym_uid|clientid', 'yclid': r'yclid', 'roistat': r'roistat(?:_visit)?'}[name]
    return set(re.findall(r'(?<![\w])(?:' + labels + r''')["']?\s*[:=]\s*["']?([^\s"'&<>;,}]+)''', text, re.I))


def row_cells(row, yclid_fields):
    result = {field: cell(row, field, 'clientid' if field == CLIENT else
                         'roistat' if field == ROISTAT else 'code' if field.endswith('SOURCE_ID') else None)
              for field in FIELDS if field != 'YCLID'}
    result['YCLID'] = yclid_cell(row, yclid_fields)
    # Text may expose a conflict, but does not silently fill a missing ClientID field.
    texts = [row.get(k) for k in ('COMMENTS', 'SOURCE_DESCRIPTION')]
    text = '\n'.join(t for t in texts if isinstance(t, str))
    for field, name in ((CLIENT, 'ym_uid'), (ROISTAT, 'roistat')):
        old = result[field]
        result[field] = Cell(old.known, old.values, old.suspicious,
                             old.conflict or len(old.values | labeled_values(text, name)) > 1)
    return result


def matrix_flags(cells):
    c, y, r = (cells[k].state for k in (CLIENT, 'YCLID', ROISTAT))
    return {'clientid': c, 'yclid': y, 'clientid_and_yclid': tri_and(c, y),
            'clientid_or_yclid': tri_or(c, y),
            'roistat_only': tri_and(r, tri_not(tri_or(c, y))),
            'none_of_three': tri_not(tri_or(c, y, r)),
            'utm': tri_or(*(cells[k].state for k in UTM)),
            'assessment_unavailable': any(cells[k].state is None for k in (CLIENT, 'YCLID', ROISTAT))}


def matrix_summary(flags):
    total = len(flags)
    return {'records': total, **{name: {
        'count': sum(row[name] is True for row in flags),
        'unknown': sum(row[name] is None for row in flags),
        'percent': round(100 * sum(row[name] is True for row in flags) / total, 2) if total else None}
        for name in MATRIX}}


def analyze_identifiers(rows, fields, period, mapping=None, source_codes=(), yclid_fields=(), *, metadata_available=True):
    mapping = mapping or {}
    cells = [row_cells(row, yclid_fields) for row in rows]
    flags = [matrix_flags(row) for row in cells]
    metrics = []
    for field in FIELDS:
        data = [row[field] for row in cells]
        frequencies = Counter(value for item in data for value in item.values)
        filled = sum(bool(item.values) for item in data)
        physical = (*yclid_fields, 'COMMENTS', 'SOURCE_DESCRIPTION') if field == 'YCLID' else (field,)
        available = any(key in fields for key in physical) or any(key in row for key in physical for row in rows)
        metrics.append({'field': field, 'available': available if available or metadata_available else None,
                        'filled': filled, 'empty': sum(item.known and not item.values for item in data),
                        'unknown': sum(not item.known and not item.values for item in data),
                        'filled_percent': round(100 * filled / len(data), 2) if data else None,
                        'unique_values': len(frequencies),
                        'repeated_values': sum(count > 1 for count in frequencies.values()),
                        'records_with_repeated_values': sum(any(frequencies[v] > 1 for v in item.values) for item in data),
                        'suspicious_records': sum(item.suspicious for item in data),
                        'conflicting_records': sum(item.conflict for item in data)})
    buckets = {name: defaultdict(list) for name in ('source', 'channel', 'week', 'status')}
    for row, flag in zip(rows, flags):
        source = code(row.get('SOURCE_ID'), 'MISSING_OR_UNSAFE_SOURCE')
        groups = {'source': source, 'channel': mapping.get(source, 'UNCLASSIFIED'),
                  'week': period.week_for(row.get('DATE_CREATE')),
                  'status': code(row.get('STATUS_ID'), 'MISSING_OR_UNSAFE_STATUS')}
        for name, key in groups.items():
            buckets[name][key].append(flag)
    # Empty weeks and configured channel categories remain explicit in the matrix.
    for week in period.weeks():
        buckets['week'][week['week']]
    for channel in sorted(CHANNELS):
        buckets['channel'][channel]
    grouped = {name: {key: matrix_summary(value) for key, value in sorted(groups.items())}
               for name, groups in buckets.items()}
    return {'identifiers': metrics, 'coverage': {'all': matrix_summary(flags), **grouped},
            'unknown_source_codes': sorted(set(buckets['source']) - set(source_codes)),
            'duplicate_signals': {
                field: {'repeated_values': next(m['repeated_values'] for m in metrics if m['field'] == field),
                        'records': next(m['records_with_repeated_values'] for m in metrics if m['field'] == field)}
                for field in (CLIENT, 'YCLID', ROISTAT)}}
