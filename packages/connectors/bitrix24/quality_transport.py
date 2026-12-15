"""Bounded pagination over the existing sanitized transport; rows stay in memory."""
import hashlib
import json
import re

from .client import APIError, SAFE_ERRORS

LOCAL_ERRORS = frozenset(('METHOD_FORBIDDEN', 'CONNECTION_DISABLED', 'INVALID_JSON',
    'INVALID_RESPONSE', 'NETWORK_ERROR', 'RESPONSE_BUDGET_EXCEEDED', 'REQUEST_BUDGET_EXCEEDED',
    'INVALID_PAGE', 'INVALID_CURSOR', 'REPEATED_PAGE', 'PAGE_BUDGET_EXCEEDED',
    'TOTAL_MISMATCH', 'MISSING_RECORD_ID', 'INVALID_METADATA', 'QUERY_BUDGET_EXCEEDED'))


def safe_error(exc):
    code = str(exc)
    return code if code in SAFE_ERRORS | LOCAL_ERRORS or re.fullmatch(r'HTTP_[0-9]{3}', code) else 'API_ERROR'


def record_id(value):
    # Lead/deal/history IDs are internal only and are never serialized in reports.
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value) if value > 0 else None
    return value if isinstance(value, str) and re.fullmatch(r'[1-9][0-9]*', value) else None


class Reader:
    def __init__(self, client, max_queries=1000, max_pages=200):
        self.client, self.max_queries, self.max_pages = client, max_queries, max_pages
        self.queries = 0

    def call(self, method, params=None):
        if self.queries >= self.max_queries:
            raise APIError('QUERY_BUDGET_EXCEEDED')
        self.queries += 1
        return self.client.call(method, params)

    def read(self, method, params, limit, *, result_key=None, id_field='ID', paginated=True):
        stats = {'method': method, 'status': 'AVAILABLE', 'api_total': None,
                 'records_received': 0, 'unique_records': 0, 'duplicate_ids': 0,
                 'missing_ids': 0, 'pages_loaded': 0, 'pagination_complete': False,
                 'truncated_by_limit': False, 'error': None}
        rows, ids, fingerprints, cursors = [], set(), set(), set()
        start = 0
        try:
            while True:
                if stats['pages_loaded'] >= self.max_pages:
                    raise APIError('PAGE_BUDGET_EXCEEDED')
                if start in cursors:
                    raise APIError('INVALID_CURSOR')
                cursors.add(start)
                data = self.call(method, dict(params or {}, start=start) if paginated else dict(params or {}))
                result = data.get('result')
                page = result.get(result_key) if result_key and isinstance(result, dict) else result
                if not isinstance(page, list) or any(not isinstance(row, dict) for row in page):
                    raise APIError('INVALID_PAGE')
                stats['pages_loaded'] += 1
                stats['records_received'] += len(page)
                fingerprint = hashlib.sha256(json.dumps(page, sort_keys=True).encode()).digest()
                repeated_page = bool(page) and fingerprint in fingerprints
                fingerprints.add(fingerprint)
                total = data.get('total')
                if isinstance(total, int) and not isinstance(total, bool) and total >= 0:
                    if stats['api_total'] is not None and stats['api_total'] != total:
                        raise APIError('TOTAL_MISMATCH')
                    stats['api_total'] = total
                # The API may return a whole page beyond the local remaining budget.
                for row in page:
                    key = row.get(id_field)
                    key = str(key) if isinstance(key, (str, int)) and not isinstance(key, bool) else None
                    if not key:
                        stats['missing_ids'] += 1
                        continue
                    if key in ids:
                        stats['duplicate_ids'] += 1
                        continue
                    ids.add(key)
                    if len(rows) >= limit:
                        stats['truncated_by_limit'] = True
                    else:
                        rows.append(row)
                stats['unique_records'] = len(ids)
                stats['records_retained'] = len(rows)
                if repeated_page:
                    raise APIError('REPEATED_PAGE')
                next_start = data.get('next')
                if not paginated and next_start is not None:
                    raise APIError('INVALID_CURSOR')
                if stats['truncated_by_limit'] or (len(rows) >= limit and next_start is not None):
                    stats['truncated_by_limit'] = True
                    break
                if next_start is None:
                    if stats['missing_ids']:
                        raise APIError('MISSING_RECORD_ID')
                    if stats['api_total'] is not None and stats['records_received'] != stats['api_total']:
                        raise APIError('TOTAL_MISMATCH')
                    stats['pagination_complete'] = True
                    break
                if not page or not isinstance(next_start, int) or isinstance(next_start, bool) or next_start <= start:
                    raise APIError('INVALID_CURSOR')
                start = next_start
        except APIError as exc:
            stats['status'], stats['error'] = 'ERROR', safe_error(exc)
        if not stats['pagination_complete'] or stats['duplicate_ids']:
            if stats['status'] != 'ERROR':
                stats['status'] = 'PARTIAL'
        return rows, stats
