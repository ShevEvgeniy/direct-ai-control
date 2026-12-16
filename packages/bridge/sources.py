"""Read-only technical CRM snapshots. Unknown business evidence stays unknown."""
from dataclasses import dataclass, field
from datetime import datetime
from urllib.parse import urlsplit

from .core import BridgeError
from packages.connectors.bitrix24.quality_transport import record_id


class SourceError(BridgeError):
    pass


def canonical_request_key(kind, identifier, parent_lead=None):
    """A converted deal retains the lead's identity, never the visitor's identity."""
    if kind == 'deal':
        identifier = parent_lead
    elif kind != 'lead':
        raise SourceError('CANONICAL_ID_UNCONFIRMED')
    key = record_id(identifier)
    if key is None:
        raise SourceError('CANONICAL_ID_UNCONFIRMED')
    return 'lead:' + key


def classification(lead, deals, settings):
    categories = {str(d.get('CATEGORY_ID')) for d in deals}
    sources = {str(lead.get('UTM_SOURCE') or '').strip().casefold()}
    sources.update(str(d.get('UTM_SOURCE') or '').strip().casefold() for d in deals)
    mik = bool(categories & settings.mik_categories or sources & settings.mik_utm)
    other = bool(sources & settings.excluded_utm)
    demo = bool(categories & settings.demo_categories)
    if demo:
        value = 'CONFLICT' if mik and categories & settings.mik_categories else 'DEMO_EXCLUDED'
    elif mik and other:
        value = 'CONFLICT'
    elif other:
        value = 'TD_VZTM'
    elif mik:
        value = 'MIKIZOL'
    else:
        value = 'UNKNOWN'
    return {'business_direction': {'value': value,
            'confidence': 'CONFIRMED' if value == 'MIKIZOL' else 'INSUFFICIENT'}}


def unknown_review(lead, history):
    from .core import BUSINESS_RULES
    return dict(request_key=canonical_request_key('lead', lead['ID']),
                evidence={k: {'status': 'UNKNOWN', 'source': 'NO_APPROVED_AUTOMATIC_EVIDENCE'}
                          for k in BUSINESS_RULES},
                **{k: None for k in BUSINESS_RULES})


@dataclass(frozen=True)
class Snapshot:
    source: tuple = field(repr=False)
    complete: bool
    lower: datetime
    upper: datetime
    coverage: dict


class CachedReader:
    """One immutable response per method/arguments for a single in-memory snapshot."""
    def __init__(self, reader):
        self.reader = reader
        self.cache = {}

    def read(self, method, params, limit, **kwargs):
        import json
        from copy import deepcopy
        key = json.dumps([method, params, limit, kwargs], sort_keys=True)
        if key not in self.cache:
            self.cache[key] = deepcopy(self.reader.read(method, params, limit, **kwargs))
        return deepcopy(self.cache[key])


class BitrixSource:
    def __init__(self, settings, *, reader=None):
        self.settings = settings
        if reader is None:
            from dataclasses import replace
            from packages.connectors.bitrix24.client import Client
            from packages.connectors.bitrix24.config import load_config
            from packages.connectors.bitrix24.quality_transport import Reader
            config = load_config()
            if not config.enabled or urlsplit(config.webhook).hostname != settings.portal:
                raise SourceError('BITRIX_CONFIGURATION_MISMATCH')
            client = Client(replace(config, retries=1), max_requests=500, min_interval=.5)
            # Read-only allowlist is deliberately narrower than the generic connector.
            client.allowed_methods = frozenset(('crm.lead.fields', 'crm.lead.list',
                                                'crm.deal.list', 'crm.stagehistory.list'))
            reader = Reader(client, max_queries=500, max_pages=100)
            self.client = client
        else:
            self.client = None
        self.reader = reader
        self.history_reader = CachedReader(reader)
        self.queries = []
        self.fields = None

    def _read(self, label, method, params, limit=1000):
        rows, stats = self.reader.read(method, params, limit)
        self.queries.append({'query': label, 'rows': len(rows),
                             'pagination_complete': stats.get('pagination_complete') is True})
        if (stats.get('pagination_complete') is not True or stats.get('duplicate_ids')
                or stats.get('status') in ('ERROR', 'PARTIAL')):
            raise SourceError('INCOMPLETE_CRM_SNAPSHOT')
        return rows

    def snapshot(self, lower, upper, *, modified=False):
        from .core import timestamp
        from collections import defaultdict
        if lower.utcoffset() is None or upper.utcoffset() is None or lower >= upper:
            raise SourceError('INVALID_SOURCE_WINDOW')
        if self.fields is None:
            fields = self.reader.call('crm.lead.fields').get('result')
            required = {'ID', 'DATE_CREATE', 'DATE_MODIFY', 'STATUS_ID', 'UF_CRM_LEAD_YM_UID'}
            if not isinstance(fields, dict) or not required <= fields.keys():
                raise SourceError('REQUIRED_CRM_FIELDS_UNAVAILABLE')
            self.fields = fields
        minimal = ['ID', 'DATE_CREATE', 'DATE_MODIFY', 'STATUS_ID', 'SOURCE_ID', 'UTM_SOURCE']
        date_field = 'DATE_MODIFY' if modified else 'DATE_CREATE'
        minima = self._read('modified_leads' if modified else 'historical_leads',
                            'crm.lead.list', {'filter': {
                                '>=' + date_field: lower.isoformat(), '<' + date_field: upper.isoformat()},
                                'select': minimal, 'order': {'ID': 'ASC'}})
        ids = [record_id(r.get('ID')) for r in minima]
        if None in ids or len(set(ids)) != len(ids):
            raise SourceError('INVALID_CRM_IDENTITIES')
        by_lead = defaultdict(list)
        for offset in range(0, len(ids), 50):
            deals = self._read('business_links', 'crm.deal.list', {'filter': {
                '@CATEGORY_ID': sorted(self.settings.mik_categories | self.settings.demo_categories),
                '@LEAD_ID': ids[offset:offset+50]},
                'select': ['ID', 'LEAD_ID', 'CATEGORY_ID', 'UTM_SOURCE'], 'order': {'ID': 'ASC'}})
            for deal in deals:
                if (str(deal.get('CATEGORY_ID')) not in self.settings.mik_categories | self.settings.demo_categories
                        or str(deal.get('LEAD_ID')) not in ids[offset:offset+50]):
                    raise SourceError('CRM_SERVER_SCOPE_MISMATCH')
                by_lead[str(deal['LEAD_ID'])].append(deal)
        classified = [(lead, classification(lead, by_lead[str(lead['ID'])], self.settings))
                      for lead in minima]
        eligible = {str(lead['ID']) for lead, group in classified
                    if group['business_direction']['value'] == 'MIKIZOL'}
        details = {}
        for offset in range(0, len(eligible), 50):
            batch = sorted(eligible, key=int)[offset:offset+50]
            rows = self._read('confirmed_mik_identifiers', 'crm.lead.list',
                              {'filter': {'@ID': batch},
                               'select': minimal + ['UF_CRM_LEAD_YM_UID'], 'order': {'ID': 'ASC'}},
                              len(batch))
            if {str(r.get('ID')) for r in rows} != set(batch):
                raise SourceError('CRM_DETAIL_SET_MISMATCH')
            details.update({str(r['ID']): r for r in rows})
        joined = []
        for lead, group in classified:
            when = timestamp(lead.get(date_field))
            if not lower <= when < upper:
                raise SourceError('CRM_SERVER_WINDOW_MISMATCH')
            if str(lead['ID']) in details:
                detail = details[str(lead['ID'])]
                if any(detail.get(k) != lead.get(k) for k in minimal):
                    raise SourceError('CRM_CHANGED_DURING_SNAPSHOT')
                lead = dict(detail)
            joined.append((dict(lead), group))
        return Snapshot(tuple(joined), True, lower, upper,
                        {'investigated': len(minima), 'confirmed_mik': len(eligible),
                         'from': lower.isoformat(), 'to_exclusive': upper.isoformat(),
                         'modified_window': modified, 'pagination_complete': True})

    def attempts(self):
        return self.client.requests_made if self.client else 0

