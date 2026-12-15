"""Documented @ID arrays and opt-in bounded group/scalar comparison."""
from collections import Counter

from .client import APIError
from .config import ConfigError
from .quality_period import parse_time
from .quality_transport import record_id, safe_error

LINK_STATES = ('LINK_RESOLVED_IN_PERIOD', 'LINK_RESOLVED_OUTSIDE_PERIOD', 'NO_LEAD_ID',
               'LINK_UNRESOLVED', 'ACCESS_DENIED', 'NOT_FOUND', 'FILTER_MISMATCH', 'UNKNOWN')


def id_filter(values):
    valid = [record_id(value) for value in values]
    if not valid or len(valid) > 50 or any(value is None or len(value) > 19 for value in valid):
        raise ConfigError('INVALID_ID_BATCH')
    return {'@ID': [int(value) for value in valid]}


def resolved_state(row, period):
    stamp = parse_time(row.get('DATE_CREATE'))
    if stamp is None: return 'UNKNOWN'
    return 'LINK_RESOLVED_IN_PERIOD' if period.start <= stamp < period.end else 'LINK_RESOLVED_OUTSIDE_PERIOD'


def control_links(reader, unresolved_ids, period, limit):
    selected = list(dict.fromkeys(record_id(value) for value in unresolved_ids))[:limit]
    if not selected:
        return [], {'selected_references': 0, 'queries_budget_estimate': 0,
                    'states': {state: 0 for state in LINK_STATES}, 'errors': {}}
    grouped, pagination = reader.read('crm.lead.list', {'filter': id_filter(selected),
        'select': ['ID', 'DATE_CREATE', 'SOURCE_ID'], 'order': {'ID': 'ASC'}}, len(selected))
    batch = {record_id(row.get('ID')): {field: row.get(field) for field in ('ID', 'DATE_CREATE', 'SOURCE_ID')}
             for row in grouped if record_id(row.get('ID')) in selected}
    states, errors, resolved = Counter(), Counter(), dict(batch)
    if pagination.get('error'):
        errors[pagination['error']] += 1
    for key in selected:
        try:
            row = reader.call('crm.lead.get', {'id': int(key)})['result']
            if not isinstance(row, dict) or record_id(row.get('ID')) != key:
                states['FILTER_MISMATCH'] += 1
                continue
            # Only technical linkage metadata is kept; discard the scalar card immediately.
            projected = {field: row.get(field) for field in ('ID', 'DATE_CREATE', 'SOURCE_ID')}
            resolved[key] = projected
            mismatch = key not in batch and pagination['pagination_complete'] and pagination['status'] != 'ERROR'
            states['FILTER_MISMATCH' if mismatch else resolved_state(projected, period)] += 1
        except APIError as exc:
            error = safe_error(exc)
            errors[error] += 1
            if key in batch:
                states[resolved_state(batch[key], period)] += 1
            else:
                states['ACCESS_DENIED' if error in ('ACCESS_DENIED', 'HTTP_403', 'insufficient_scope') else
                       'NOT_FOUND' if error in ('NOT_FOUND', 'ERROR_NOT_FOUND', 'HTTP_404') else 'LINK_UNRESOLVED'] += 1
    return list(resolved.values()), {'selected_references': len(selected),
        'queries_budget_estimate': 1 + len(selected), 'group_pagination': pagination,
        'states': {state: states[state] for state in LINK_STATES}, 'errors': dict(errors),
        'empty_group_proves_deletion': False}


def summarize_links(deals, leads, period, control=None):
    lookup = {record_id(row.get('ID')): row for row in leads if record_id(row.get('ID'))}
    no_id = 0
    counts = Counter()
    unique = {state: set() for state in LINK_STATES}
    for deal in deals:
        key = record_id(deal.get('LEAD_ID'))
        if key is None:
            no_id += 1
            continue
        state = resolved_state(lookup[key], period) if key in lookup else 'LINK_UNRESOLVED'
        counts[state] += 1
        unique[state].add(key)
    return {'deals': len(deals), 'deals_without_lead_id': no_id,
        'deals_by_state': {state: no_id if state == 'NO_LEAD_ID' else counts[state] for state in LINK_STATES},
        'unique_references_by_state': {state: len(unique[state]) for state in LINK_STATES},
        'unresolved_deals': counts['LINK_UNRESOLVED'] + counts['UNKNOWN'],
        'unresolved_unique_lead_references': len(unique['LINK_UNRESOLVED'] | unique['UNKNOWN']),
        'control': control or {'selected_references': 0, 'states': {}, 'errors': {}},
        'interpretation': 'NOT_FOUND_IS_AN_API_RESULT_NOT_PROOF_OF_DELETION'}
