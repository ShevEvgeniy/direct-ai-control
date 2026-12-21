"""Metrika multipart protocol with an injected wire. Default wire is locked.

No session, token loader, environment switch or real socket is created here.
ACC-006.2.2 must separately review and authorize any future network binding.
"""
import csv
import io
import json
import re
from dataclasses import dataclass, field

from .core import TARGET, valid_client_id
from .delivery import API_STATES, COUNTER, DeliveryError, Receipt, utc_now

ORIGIN = 'https://api-metrika.yandex.net'


class TransportError(DeliveryError):
    def __init__(self, code, *, uncertain=True, retry_after=5):
        self.code, self.uncertain, self.retry_after = code, uncertain, retry_after
        super().__init__(code)


@dataclass(frozen=True)
class WireRequest:
    method: str
    path: str
    headers: dict = field(repr=False)
    params: dict
    files: dict | None = field(default=None, repr=False)
    timeout_seconds: int = 30
    allow_redirects: bool = False


@dataclass(frozen=True)
class WireReply:
    status_code: int
    body: bytes = field(repr=False)
    headers: dict = field(default_factory=dict, repr=False)


class MetrikaHTTPSWire:
    """Concrete bounded HTTP mapping, accepting ONLY an explicit fake session.

    A real requests.Session has no synthetic_only marker and is rejected. No
    release switch exists in this task. A future network binding needs review.
    """
    def __init__(self, *, session=None):
        if session is not None and getattr(session, 'synthetic_only', False) is not True:
            raise TransportError('NETWORK_DISABLED', uncertain=False)
        self._session = session

    def __repr__(self):
        return 'MetrikaHTTPSWire(live=LOCKED)'

    def __call__(self, request):
        if self._session is None:
            raise TransportError('NETWORK_DISABLED', uncertain=False)
        base = '/management/v1/counter/' + COUNTER + '/offline_conversions/'
        if not ((request.method == 'POST' and request.path == base + 'upload'
                 and request.params == {'type': 'BASIC'} and request.files)
                or (request.method == 'GET' and re.fullmatch(re.escape(base) + r'uploading/[1-9][0-9]*', request.path)
                    and not request.params and request.files is None)):
            raise TransportError('METHOD_FORBIDDEN', uncertain=False)
        response = None
        try:
            response = self._session.request(request.method, ORIGIN + request.path,
                headers=request.headers, params=request.params, files=request.files,
                timeout=30, verify=True, allow_redirects=False, stream=True)
            body = bytearray()
            for chunk in response.iter_content(65536):
                body.extend(chunk)
                if len(body) > 1024 * 1024:
                    raise TransportError('INVALID_RESPONSE')
            # Caller never persists the remote body or its error message.
            return WireReply(response.status_code, bytes(body),
                             {'Retry-After': response.headers.get('Retry-After', '5')})
        except TransportError:
            raise
        except TimeoutError:
            raise TransportError('TIMEOUT') from None
        except Exception:
            raise TransportError('TRANSPORT_ERROR') from None
        finally:
            if response is not None:
                response.close()


def validate_csv(body, now):
    if not isinstance(body, bytes) or not 1 <= len(body) <= 1024:
        raise TransportError('INVALID_CSV', uncertain=False)
    try:
        rows = list(csv.reader(io.StringIO(body.decode('utf-8')), strict=True))
        if (len(rows) != 2 or rows[0] != ['ClientId', 'Target', 'DateTime']
                or len(rows[1]) != 3 or not valid_client_id(rows[1][0])
                or rows[1][1] != TARGET or not re.fullmatch('[0-9]+', rows[1][2])
                or now.utcoffset() is None or not 0 <= int(rows[1][2]) < now.timestamp()):
            raise ValueError()
    except (ValueError, UnicodeError, csv.Error, OverflowError):
        raise TransportError('INVALID_CSV', uncertain=False) from None


def _pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError()
        result[key] = value
    return result


class MetrikaDeliveryClient:
    """Exchange must be explicitly injected for synthetic protocol tests.

    With no exchange, both uploads AND status reads fail before any I/O. The
    application also refuses to bind this client to a production submission.
    """
    def __init__(self, *, exchange=None, token=None, counter_id=COUNTER):
        if counter_id != COUNTER:
            raise TransportError('COUNTER_MISMATCH', uncertain=False)
        if exchange is not None and (not callable(exchange) or not isinstance(token, str) or not token):
            raise TransportError('INVALID_MOCK_WIRE', uncertain=False)
        self._exchange, self._token, self.counter_id = exchange, token, counter_id

    @property
    def is_mock(self):
        return self._exchange is not None

    def __repr__(self):
        return 'MetrikaDeliveryClient(network_default=LOCKED)'

    def _call(self, method, path, *, files=None):
        if self._exchange is None:
            raise TransportError('NETWORK_DISABLED', uncertain=False)
        base = '/management/v1/counter/' + self.counter_id + '/offline_conversions/'
        if not ((method == 'POST' and path == base + 'upload' and files)
                or (method == 'GET' and re.fullmatch(re.escape(base) + r'uploading/[1-9][0-9]*', path) and files is None)):
            raise TransportError('METHOD_FORBIDDEN', uncertain=False)
        request = WireRequest(method, path, {'Authorization': 'OAuth ' + self._token},
                              {'type': 'BASIC'} if method == 'POST' else {}, files)
        try:
            reply = self._exchange(request)
        except TimeoutError:
            raise TransportError('TIMEOUT') from None
        except ConnectionError:
            raise TransportError('CONNECTION_LOST') from None
        except TransportError:
            raise
        except Exception:
            raise TransportError('TRANSPORT_ERROR') from None
        if not isinstance(reply, WireReply) or type(reply.status_code) is not int:
            raise TransportError('INVALID_RESPONSE')
        if reply.status_code != 200:
            code = ('HTTP_' + str(reply.status_code) if reply.status_code in (400, 401, 403, 429, 500, 502, 503, 504)
                    else 'REDIRECT_BLOCKED' if 300 <= reply.status_code < 400 else 'HTTP_ERROR')
            try:
                delay = float(reply.headers.get('Retry-After', '5'))
                delay = delay if 0 <= delay <= 60 else 60
            except (TypeError, ValueError, OverflowError):
                delay = 5
            raise TransportError(code, uncertain=reply.status_code not in (400, 401, 403), retry_after=delay)
        try:
            if not isinstance(reply.body, bytes) or len(reply.body) > 1024 * 1024:
                raise ValueError()
            payload = json.loads(reply.body.decode('utf-8'), object_pairs_hook=_pairs)
            item = payload.get('uploading') if isinstance(payload, dict) else None
            if not isinstance(item, dict):
                raise ValueError()
        except (ValueError, TypeError, UnicodeError):
            raise TransportError('INVALID_RESPONSE') from None
        uid = item.get('id')
        if type(uid) is not int or uid <= 0 or len(str(uid)) > 20:
            raise TransportError('MISSING_UPLOAD_ID')
        status = item.get('status')
        counts = [item.get(k) for k in ('source_quantity', 'line_quantity', 'linked_quantity')]
        valid = (status in API_STATES
                 and all(v is None or type(v) is int and v >= 0 for v in counts)
                 and item.get('type', 'BASIC') == 'BASIC'
                 and item.get('client_id_type', 'CLIENT_ID') == 'CLIENT_ID')
        return Receipt(str(uid), status if status in API_STATES else None,
                       *(v if type(v) is int and v >= 0 else None for v in counts), valid=valid)

    def upload(self, body, *, now=None):
        validate_csv(body, now or utc_now())
        return self._call('POST', '/management/v1/counter/' + self.counter_id + '/offline_conversions/upload',
                          files={'file': ('offline.csv', body, 'text/csv; charset=utf-8')})

    def status(self, upload_id):
        if not isinstance(upload_id, str) or not re.fullmatch('[1-9][0-9]{0,19}', upload_id):
            raise TransportError('INVALID_UPLOAD_ID', uncertain=False)
        receipt = self._call('GET', '/management/v1/counter/' + self.counter_id + '/offline_conversions/uploading/' + upload_id)
        if receipt.upload_id != upload_id:
            raise TransportError('UPLOAD_ID_MISMATCH')
        return receipt
