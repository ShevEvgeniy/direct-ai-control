"""Bounded REST transport. Never include remote text in errors."""
import hashlib
import json
import time
import requests

ALLOWED = frozenset(('profile', 'scope', 'crm.lead.fields', 'crm.lead.list',
                     'crm.lead.get', 'crm.status.list', 'crm.stagehistory.list',
                     'crm.deal.fields', 'crm.deal.list'))
# Opt-in read endpoint for deal pipeline metadata; ACC-003.1 keeps its nine methods.
ADDITIONAL_READ_METHODS = frozenset(('crm.category.list',))
SAFE_ERRORS = frozenset(('ACCESS_DENIED', 'INVALID_CREDENTIALS', 'NO_AUTH_FOUND',
                         'ERROR_METHOD_NOT_FOUND', 'insufficient_scope',
                         'QUERY_LIMIT_EXCEEDED', 'INVALID_PARAMETER', 'NOT_FOUND', 'ERROR_NOT_FOUND'))

class APIError(RuntimeError):
    pass

class Client:
    def __init__(self, config, session=None, sleep=time.sleep, *,
                 extra_read_methods=(), max_requests=10000, min_interval=0):
        if not set(extra_read_methods) <= ADDITIONAL_READ_METHODS:
            raise APIError('METHOD_FORBIDDEN')
        if not isinstance(max_requests, int) or max_requests < 1 or not 0 <= min_interval <= 60:
            raise APIError('INVALID_REQUEST_BUDGET')
        self.config = config
        self.allowed_methods = ALLOWED | frozenset(extra_read_methods)
        self.max_requests = max_requests
        self.min_interval = min_interval
        self.requests_made = 0
        self.session = session or requests.Session()
        self.session.trust_env = False
        self.sleep = sleep
        self.bytes_received = 0
        self.last_page = {}

    def call(self, method, params=None):
        if method not in self.allowed_methods:
            raise APIError('METHOD_FORBIDDEN')
        if not self.config.webhook or not self.config.enabled:
            raise APIError('CONNECTION_DISABLED')
        for attempt in range(self.config.retries + 1):
            if self.requests_made >= self.max_requests:
                raise APIError('REQUEST_BUDGET_EXCEEDED')
            if self.min_interval:
                self.sleep(self.min_interval)
            self.requests_made += 1
            retry = False
            retry_after = None
            try:
                with self.session.post(self.config.webhook + method + '.json',
                                       json=params or {}, timeout=self.config.timeout,
                                       allow_redirects=False, stream=True) as response:
                    status = response.status_code
                    if status == 429 or 500 <= status < 600:
                        retry = True
                        code = 'HTTP_' + str(status)
                        header = getattr(response, 'headers', {}).get('Retry-After', '')
                        if str(header).isdigit():
                            retry_after = min(int(header), 60) if len(str(header)) < 10 else 60
                    else:
                        if not 200 <= status < 300:
                            raise APIError('HTTP_' + str(status))
                        chunks = []
                        size = 0
                        for chunk in response.iter_content(65536):
                            size += len(chunk)
                            self.bytes_received += len(chunk)
                            if size > 4 * 1024 * 1024 or self.bytes_received > 80 * 1024 * 1024:
                                raise APIError('RESPONSE_BUDGET_EXCEEDED')
                            chunks.append(chunk)
                        try:
                            data = json.loads(b''.join(chunks))
                        except (ValueError, UnicodeError):
                            raise APIError('INVALID_JSON') from None
                        if not isinstance(data, dict):
                            raise APIError('INVALID_RESPONSE')
                        if 'error' in data:
                            code = data['error']
                            code = code if isinstance(code, str) and code in SAFE_ERRORS else 'REST_ERROR'
                            if code == 'QUERY_LIMIT_EXCEEDED':
                                retry = True
                            else:
                                raise APIError(code)
                        elif 'result' not in data:
                            raise APIError('INVALID_RESPONSE')
                        else:
                            return data
            except requests.RequestException:
                retry, code = True, 'NETWORK_ERROR'
            if retry and attempt < self.config.retries:
                self.sleep(retry_after if retry_after is not None else min(2 ** attempt, 8))
            else:
                raise APIError(code) from None

    def pages(self, method, params=None, result_key=None):
        start, count, cursors, fingerprints = 0, 0, set(), set()
        self.last_page = {'complete': False, 'total': None, 'count': 0}
        while True:
            if start in cursors:
                raise APIError('REPEATED_CURSOR')
            cursors.add(start)
            data = self.call(method, dict(params or {}, start=start))
            result = data['result']
            rows = result.get(result_key) if result_key and isinstance(result, dict) else result
            if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                raise APIError('INVALID_PAGE')
            fingerprint = hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).digest()
            if rows and fingerprint in fingerprints:
                raise APIError('REPEATED_PAGE')
            fingerprints.add(fingerprint)
            total = data.get('total')
            if isinstance(total, int) and total >= 0:
                self.last_page['total'] = total
            for row in rows:
                if count >= self.config.max_records:
                    return
                count += 1
                self.last_page['count'] = count
                yield row
            next_start = data.get('next')
            if next_start is None:
                self.last_page['complete'] = True
                return
            if count >= self.config.max_records:
                return
            if not rows or not isinstance(next_start, int) or next_start <= start:
                raise APIError('INVALID_CURSOR')
            start = next_start
