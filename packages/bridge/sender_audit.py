"""Read-only sender audit helpers; no credentials, network or delivery transport."""
import re


class AuditError(ValueError):
    """Fixed safe diagnostic code."""


def metrika_read_guard(method, path, counters=('64419943', '96671860')):
    cdp = re.fullmatch(r'/cdp/api/v1/counter/([0-9]+)/last_uploadings', path)
    if method == 'GET' and cdp and cdp[1] in counters:
        return
    match = re.fullmatch(r'/management/v1/counter/([0-9]+)(?:/(.*))?', path)
    if method != 'GET' or not match or match[1] not in counters:
        raise AuditError('METRIKA_READ_SCOPE_BLOCKED')
    tail = match[2] or ''
    if tail not in ('', 'goals', 'offline_conversions/uploadings') and not re.fullmatch(
            r'offline_conversions/uploading/[0-9]+', tail):
        raise AuditError('METRIKA_READ_SCOPE_BLOCKED')


def metrika_aggregate_guard(method, path, params):
    """Only aggregate goal counts; no visitor dimensions or identifier filters."""
    if (method != 'GET' or path != '/stat/v1/data'
            or str(params.get('ids')) not in ('64419943', '96671860')
            or set(params) - {'ids', 'metrics', 'date1', 'date2', 'accuracy', 'limit'}):
        raise AuditError('METRIKA_AGGREGATE_SCOPE_BLOCKED')
    metrics = str(params.get('metrics', '')).split(',')
    if not 1 <= len(metrics) <= 20 or any(
            not re.fullmatch(r'ym:s:goal[0-9]+reaches', m) for m in metrics):
        raise AuditError('METRIKA_AGGREGATE_SCOPE_BLOCKED')


def read_offset_pages(fetch, *, key, limit=1000, max_pages=500):
    """Read until an empty page, including server-capped short pages.

    Completion is only the visible API catalogue, never proof of retention or
    of delivery of an individual event. Failures retain partial safe coverage.
    """
    if type(limit) is not int or not 1 <= limit <= 10000 or max_pages < 1:
        raise AuditError('INVALID_PAGE_LIMIT')
    rows, seen, offset = [], set(), 0
    coverage = dict(pages=0, records=0, complete=False, stop='PAGE_BUDGET',
                    duplicate_ids=0, historical_retention='UNKNOWN')
    for _ in range(max_pages):
        coverage['pages'] += 1
        try:
            payload = fetch(limit, offset)
        except Exception as error:
            coverage.update(stop='READ_FAILED', error_type=type(error).__name__)
            return rows, coverage
        if not isinstance(payload, dict) or not isinstance(payload.get(key), list):
            coverage['stop'] = 'INVALID_PAGE'
            return rows, coverage
        batch = payload[key]
        if not batch:
            coverage.update(complete=True, stop='EMPTY_PAGE')
            return rows, coverage
        for item in batch:
            if (not isinstance(item, dict) or type(item.get('id')) not in (int, str)
                    or not re.fullmatch('[0-9]+', str(item['id']))):
                coverage['stop'] = 'INVALID_IDENTITY'
                return rows, coverage
            identity = str(item['id'])
            if identity in seen:
                coverage['duplicate_ids'] += 1
                coverage['stop'] = 'DUPLICATE_OR_MOVING_CATALOGUE'
                return rows, coverage
            seen.add(identity)
            rows.append(item)
            coverage['records'] = len(rows)
        offset += len(batch)
    return rows, coverage


def redact(value):
    """Mask contacts and secret-bearing URL shapes in selected metadata text."""
    text = str(value or '')
    text = re.sub(r'https?://[^\s]+/rest/[^\s]+', '[WEBHOOK_REDACTED]', text)
    text = re.sub(r'[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}', '[EMAIL_REDACTED]', text)
    text = re.sub(r'(?<![\w])\+?[78][\s().-]*(?:[0-9][\s().-]*){10}(?![0-9])',
                  '[PHONE_REDACTED]', text)
    return text[:500]


def exact_target(goal, target='mikizol_qualified_lead'):
    """An exact JS condition, not a fuzzy display-name coincidence."""
    return goal.get('type') == 'action' and any(
        isinstance(c, dict) and c.get('type') == 'exact' and c.get('url') == target
        for c in goal.get('conditions', ()))


def retarget_arguments(item):
    """Direct v5 uses Arguments.ExternalId for BOTH goals and segments."""
    rules = item.get('Rules')
    if not isinstance(rules, list):
        raise AuditError('RETARGETING_RULE_SCHEMA_UNKNOWN')
    result = []
    for index, rule in enumerate(rules):
        if not isinstance(rule, dict) or not isinstance(rule.get('Arguments'), list):
            raise AuditError('RETARGETING_RULE_SCHEMA_UNKNOWN')
        for argument in rule['Arguments']:
            identifier = str(argument.get('ExternalId')) if isinstance(argument, dict) else ''
            if not re.fullmatch('[0-9]+', identifier):
                raise AuditError('RETARGETING_RULE_SCHEMA_UNKNOWN')
            result.append(dict(external_id=identifier, rule_index=index,
                               operator=rule.get('Operator'),
                               membership_days=argument.get('MembershipLifeSpan')))
    return result


def read_time_pages(fetch, *, limit=1000, max_pages=100):
    """CDP uses a strictly older timestamp cursor, not numeric offsets.

    Timestamp ties at a full-page boundary cannot establish exhaustive history.
    """
    if type(limit) is not int or not 1 <= limit <= 1000 or max_pages < 1:
        raise AuditError('INVALID_PAGE_LIMIT')
    rows, seen, cursor = [], set(), None
    coverage = dict(pages=0, records=0, traversal_complete=False,
                    boundary_ties_possible=False, historical_retention='UNKNOWN',
                    stop='PAGE_BUDGET')
    for _ in range(max_pages):
        coverage['pages'] += 1
        try:
            payload = fetch(limit, cursor)
        except Exception as error:
            coverage.update(stop='READ_FAILED', error_type=type(error).__name__)
            return rows, coverage
        batch = payload.get('uploadings') if isinstance(payload, dict) else None
        if not isinstance(batch, list):
            coverage['stop'] = 'INVALID_PAGE'
            return rows, coverage
        if not batch:
            coverage.update(traversal_complete=True, stop='EMPTY_PAGE')
            return rows, coverage
        for item in batch:
            if not isinstance(item, dict) or not item.get('uploading_id') or not isinstance(item.get('datetime'), str):
                coverage['stop'] = 'INVALID_IDENTITY_OR_TIME'
                return rows, coverage
            if item['uploading_id'] in seen:
                coverage['stop'] = 'DUPLICATE_OR_IGNORED_CURSOR'
                return rows, coverage
            if cursor is not None and item['datetime'] >= cursor:
                coverage['stop'] = 'NON_MONOTONIC_CURSOR'
                return rows, coverage
            seen.add(item['uploading_id'])
            rows.append(item)
        cursor = min(item['datetime'] for item in batch)
        coverage['records'] = len(rows)
        coverage['boundary_ties_possible'] |= len(batch) >= limit
    return rows, coverage
