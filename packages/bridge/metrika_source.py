"""Streaming Metrika read adapter; the sole permitted POST creates a visits export."""
import csv
import importlib
import re
import sys
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from .core import valid_client_id, timestamp
from .sources import SourceError

FIELDS = ('ym:s:visitID', 'ym:s:clientID', 'ym:s:dateTime')
SOURCE_FIELDS = ('ym:s:lastAdvEngine', 'ym:s:lastDirectClickOrder',
                 'ym:s:lastTrafficSource', 'ym:s:lastSearchEngineRoot',
                 'ym:s:lastDirectPlatformType', 'ym:s:lastDirectConditionType')


class VisitIndex:
    def __init__(self, settings):
        self.settings = settings
        self.by_client = defaultdict(list)
        self.identities = {}
        self.complete = False
        self.coverage = {}

    def add(self, counter, visit_id, client_id, when, *, paid_origin=False, campaign=None,
            source_evidence=None):
        identity = (str(counter), str(visit_id))
        item = {'counter': str(counter), 'client_id': client_id,
                'time': when.isoformat(), 'unambiguous': True}
        if paid_origin is True:
            item['paid_origin'] = True
            if isinstance(campaign, str) and re.fullmatch('[1-9][0-9]*', campaign):
                item['direct_campaign'] = campaign
        if source_evidence is not None:
            # Retain only small documented enum fields, never URLs or phrases.
            item['source_evidence'] = {
                key: value if isinstance(value, str) and re.fullmatch('[a-z_0-9]{1,40}', value) else ''
                for key, value in source_evidence.items() if key in SOURCE_FIELDS}
        if identity in self.identities:
            if self.identities[identity] != item:
                raise SourceError('CONFLICTING_VISIT_IDENTITY')
            return
        self.identities[identity] = item
        self.by_client[client_id].append(item)

    def matches(self, lead, history):
        if not self.complete:
            raise SourceError('INCOMPLETE_VISIT_INDEX')
        cid = lead.get('UF_CRM_LEAD_YM_UID')
        if not valid_client_id(cid):
            return []
        try:
            created = timestamp(lead['DATE_CREATE'])
            first = history['first_confirmed']
        except (KeyError, ValueError, TypeError):
            return []
        if first is None:
            return []
        # Do not select the latest visit merely because several plausible visits exist.
        return [dict(v) for v in self.by_client.get(cid, ())
                if timestamp(v['time']) <= created <= first]

    def exact_match(self, cid):
        return valid_client_id(cid) and bool(self.by_client.get(cid))


class MetrikaSource:
    def __init__(self, settings, token, *, session=None, client_factory=None,
                 cjm_root=Path('C:/CJM_Workbench'), sleep=time.sleep):
        if not isinstance(token, str) or not token:
            raise SourceError('METRIKA_TOKEN_MISSING')
        import requests
        self.settings, self.sleep = settings, sleep
        self.session = session or requests.Session()
        self.session.trust_env = False
        self.attempts = 0
        self.log = []
        self.exports = []
        self.fields = FIELDS
        self.max_bytes = 250 * 1024 * 1024
        self.bytes_downloaded = 0
        if client_factory is None:
            # Existing CJM SDK, without importing its ingestion/storage pipeline.
            sys.path.insert(0, str(cjm_root))
            try:
                sdk = importlib.import_module('app.metrica.client')
                client_factory = sdk.YandexMetricaClient
            except ImportError:
                raise SourceError('CJM_METRIKA_CLIENT_UNAVAILABLE') from None
            self.response_factory = sdk.HttpResponse
        else:
            self.response_factory = lambda status, body, headers: type(
                'Response', (), {'status_code': status, 'body': body, 'headers': headers})()
        self.client = client_factory(token, max_retries=0, transport=self.transport)
        self._headers = {'Authorization': 'OAuth ' + token}

    def guard(self, method, path, params):
        match = re.fullmatch(r'/management/v1/counter/([0-9]+)(?:/(.*))?', path)
        if not match or match[1] not in (self.settings.main_counter, self.settings.control_counter):
            raise SourceError('METRIKA_SCOPE_BLOCKED')
        tail = match[2] or ''
        allowed_get = (not tail or tail in ('logrequests', 'logrequests/evaluate')
                       or re.fullmatch(r'logrequest/[0-9]+(?:/part/[0-9]+/download)?', tail))
        allowed_post = tail == 'logrequests' and params.get('source') == 'visits'
        if method == 'POST':
            if (not allowed_post or set(str(params.get('fields', '')).split(',')) != set(self.fields)
                    or not set(FIELDS) <= set(self.fields)
                    or not set(self.fields) <= set(FIELDS) | set(SOURCE_FIELDS)):
                raise SourceError('METRIKA_WRITE_BLOCKED')
        elif method != 'GET' or not allowed_get:
            raise SourceError('METRIKA_WRITE_BLOCKED')
        return match[1]

    def _request(self, method, path, params, *, stream=False):
        self.guard(method, path, params)
        if self.attempts >= 150:
            raise SourceError('METRIKA_REQUEST_BUDGET')
        self.attempts += 1
        self.sleep(.3)
        try:
            response = self.session.request(
                method, 'https://api-metrika.yandex.net' + path,
                headers=self._headers, params=params, timeout=60,
                allow_redirects=False, stream=stream)
        except Exception:
            raise SourceError('METRIKA_TRANSPORT_ERROR') from None
        self.log.append({'method': method, 'path': path, 'http': response.status_code})
        if response.status_code == 429:
            try:
                delay = float(response.headers.get('Retry-After', '5'))
            except ValueError:
                delay = 5
            response.close()
            if delay <= 60:
                self.sleep(max(1, delay))
            raise SourceError('METRIKA_RATE_LIMITED')
        if response.status_code != 200:
            response.close()
            raise SourceError('METRIKA_READ_FAILED')
        return response

    def transport(self, **kwargs):
        path, params = kwargs['path'], kwargs.get('params') or {}
        response = self._request(kwargs['method'], path, params)
        try:
            body = response.content
            if len(body) > 4 * 1024 * 1024:
                raise SourceError('METRIKA_METADATA_SIZE_LIMIT')
            return self.response_factory(response.status_code, body, dict(response.headers))
        finally:
            response.close()

    def get(self, path, params=None):
        try:
            return self.client._request_json('GET', path, params=params or {})
        except SourceError:
            raise
        except Exception:
            raise SourceError('METRIKA_RESPONSE_INVALID') from None

    def validate(self):
        metadata = {}
        for counter in (self.settings.main_counter, self.settings.control_counter):
            info = self.get('/management/v1/counter/' + counter).get('counter', {})
            if (str(info.get('id')) != counter
                    or info.get('time_zone_name') != self.settings.timezone):
                raise SourceError('COUNTER_ID_OR_TIMEZONE_MISMATCH')
            if counter == self.settings.main_counter:
                host = urlsplit('https://' + str(info.get('site', '')).removeprefix(
                    'https://').removeprefix('http://')).hostname
                if host != self.settings.main_site:
                    raise SourceError('MAIN_COUNTER_SITE_MISMATCH')
            metadata[counter] = {'available': True, 'timezone': info['time_zone_name'],
                                 'role': 'MAIN' if counter == self.settings.main_counter else 'CONTROL'}
        return metadata

    @staticmethod
    def compatible(job, first, last, fields=FIELDS):
        return (job.get('source') == 'visits' and job.get('status') == 'processed'
                and str(job.get('date1', ''))[:10] <= first
                and str(job.get('date2', ''))[:10] >= last
                and set(fields) <= set(job.get('fields') or ()))

    def visits(self, first, last):
        index = VisitIndex(self.settings)
        zone = ZoneInfo(self.settings.timezone)
        for counter in (self.settings.main_counter, self.settings.control_counter):
            root = '/management/v1/counter/' + counter
            available = self.get(root + '/logrequests').get('requests', [])
            usable = [j for j in available if self.compatible(j, first, last, self.fields)]
            if usable:
                job = min(usable, key=lambda j: (int(j.get('size') or 0), len(j.get('fields') or ())))
                reused = True
            else:
                pending = [j for j in available if j.get('source') == 'visits'
                           and j.get('status') in ('created', 'processing', 'awaiting_retry')
                           and str(j.get('date1', ''))[:10] <= first
                           and str(j.get('date2', ''))[:10] >= last
                           and set(self.fields) <= set(j.get('fields') or ())]
                if pending:
                    # Do not create another identical export after a delayed run.
                    raise SourceError('LOGS_EXPORT_PENDING')
                params = {'source': 'visits', 'date1': first, 'date2': last,
                          'fields': ','.join(self.fields)}
                estimate = self.get(root + '/logrequests/evaluate', params).get('log_request_evaluation', {})
                if (estimate.get('possible') is not True
                        or not isinstance(estimate.get('expected_size'), int)
                        or not 0 <= estimate['expected_size'] <= self.max_bytes):
                    raise SourceError('LOGS_ESTIMATE_NOT_SAFE')
                try:
                    job = self.client.create_log_request(counter_id=counter, source='visits',
                                                        date1=first, date2=last, fields=list(self.fields))['log_request']
                except SourceError:
                    raise
                except Exception:
                    raise SourceError('LOGS_CREATION_FAILED') from None
                reused = False
            rid = str(job.get('request_id'))
            if not re.fullmatch('[0-9]+', rid):
                raise SourceError('INVALID_EXPORT_METADATA')
            for attempt in range(30):
                job = self.get(root + '/logrequest/' + rid).get('log_request', {})
                if job.get('status') == 'processed':
                    break
                if job.get('status') in ('failed', 'canceled', 'cleaned_by_user',
                                       'processing_failed', 'cleaned_automatically_as_too_old'):
                    raise SourceError('LOGS_EXPORT_FAILED')
                self.sleep(2)
            if not self.compatible(job, first, last, self.fields):
                raise SourceError('INCOMPLETE_LOGS_METADATA')
            if str(job.get('counter_id', counter)) != counter:
                raise SourceError('EXPORT_COUNTER_MISMATCH')
            parts = job.get('parts')
            if not isinstance(parts, list):
                raise SourceError('MISSING_EXPORT_PARTS')
            if len({str(p.get('part_number')) for p in parts}) != len(parts):
                raise SourceError('DUPLICATE_EXPORT_PARTS')
            count, skipped = 0, 0
            for part in parts:
                number = str(part.get('part_number'))
                if not re.fullmatch('[0-9]+', number):
                    raise SourceError('INVALID_EXPORT_PART')
                response = self._request('GET', root + '/logrequest/' + rid +
                                         '/part/' + number + '/download', {}, stream=True)
                try:
                    response.encoding = 'utf-8'
                    def lines():
                        for line in response.iter_lines(chunk_size=65536, decode_unicode=True):
                            if isinstance(line, bytes):
                                line = line.decode('utf-8')
                            self.bytes_downloaded += len(line.encode('utf-8')) + 1
                            if self.bytes_downloaded > self.max_bytes:
                                raise SourceError('LOGS_BYTES_BUDGET')
                            yield line
                    rows = csv.DictReader(lines(), delimiter='\t')
                    if not set(self.fields) <= set(rows.fieldnames or ()):
                        raise SourceError('INCOMPLETE_LOGS_FIELDS')
                    for row in rows:
                        cid = row['ym:s:clientID']
                        vid = row['ym:s:visitID']
                        raw = row['ym:s:dateTime']
                        count += 1
                        if not valid_client_id(cid):
                            skipped += 1
                            continue
                        if not isinstance(vid, str) or not re.fullmatch('[1-9][0-9]*', vid):
                            raise SourceError('INVALID_VISIT_ID')
                        when = datetime.fromisoformat(raw)
                        if when.utcoffset() is None:
                            when = when.replace(tzinfo=zone)
                        # Superset exports are reusable, but retain only requested dates/columns.
                        if first <= when.astimezone(zone).date().isoformat() <= last:
                            campaign = row.get('ym:s:lastDirectClickOrder', '')
                            paid = (counter == self.settings.main_counter
                                    and row.get('ym:s:lastAdvEngine') == 'ya_direct'
                                    and bool(re.fullmatch('[1-9][0-9]*', campaign)))
                            index.add(counter, vid, cid, when, paid_origin=paid,
                                      campaign=campaign if paid else None,
                                      source_evidence={key: row.get(key, '') for key in SOURCE_FIELDS}
                                      if any(key in self.fields for key in SOURCE_FIELDS[2:]) else None)
                except SourceError:
                    raise
                except Exception:
                    raise SourceError('LOGS_STREAM_INVALID') from None
                finally:
                    response.close()
            index.coverage[counter] = {'from': first, 'to': last, 'rows_read': count,
                                       'invalid_client_ids': skipped, 'parts': len(parts),
                                       'reused_server_export': reused}
            self.exports.append({'counter': counter, 'reused': reused, 'rows': count, 'parts': len(parts)})
        index.complete = True
        return index
