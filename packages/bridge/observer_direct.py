"""Small read-only Direct catalogue. No campaign names or client data are kept."""
import re

from .sources import SourceError


class DirectCatalogue:
    def __init__(self, token, *, read_only=True, session=None):
        import requests
        if not isinstance(token, str) or not token or read_only is not True:
            raise SourceError('DIRECT_READ_CONFIGURATION_REQUIRED')
        self._token = token
        self.session = session or requests.Session()
        self.session.trust_env = False
        self.calls = 0
        self.bytes_received = 0
        self.campaigns = {}
        self.complete = False

    def _get(self, service, params):
        if service not in ('clients', 'campaigns', 'strategies') or self.calls >= 12:
            raise SourceError('DIRECT_READ_BUDGET')
        self.calls += 1
        response = None
        try:
            response = self.session.post('https://api.direct.yandex.com/json/v501/' + service,
                headers={'Authorization': 'Bearer ' + self._token,
                         'Client-Login': 'mymikizol', 'Accept-Language': 'ru'},
                json={'method': 'get', 'params': params}, timeout=30,
                allow_redirects=False, stream=True)
            if response.status_code != 200:
                raise SourceError('DIRECT_READ_HTTP_ERROR')
            raw = bytearray()
            for chunk in response.iter_content(65536):
                raw.extend(chunk)
                self.bytes_received += len(chunk)
                if len(raw) > 4*1024*1024 or self.bytes_received > 8*1024*1024:
                    raise SourceError('DIRECT_READ_BYTES_BUDGET')
            import json
            data = json.loads(raw)
            if not isinstance(data, dict) or data.get('error') or not isinstance(data.get('result'), dict):
                raise SourceError('DIRECT_READ_INVALID_RESPONSE')
            return data['result']
        except SourceError:
            raise
        except Exception:
            raise SourceError('DIRECT_READ_FAILED') from None
        finally:
            if response is not None:
                response.close()

    def _pages(self, service, params, key):
        rows, seen, offset = [], set(), 0
        for _ in range(8):
            data = self._get(service, dict(params, Page={'Limit': 1000, 'Offset': offset}))
            batch = data.get(key)
            if not isinstance(batch, list):
                raise SourceError('DIRECT_CATALOGUE_INCOMPLETE')
            for item in batch:
                identity = str(item.get('Id', '')) if isinstance(item, dict) else ''
                if not re.fullmatch('[1-9][0-9]*', identity) or identity in seen:
                    raise SourceError('DIRECT_CATALOGUE_IDENTITY')
                seen.add(identity)
                rows.append(item)
            cursor = data.get('LimitedBy')
            if cursor is None:
                return rows
            if type(cursor) is not int or cursor <= offset or not batch:
                raise SourceError('DIRECT_CATALOGUE_CURSOR')
            offset = cursor
        raise SourceError('DIRECT_CATALOGUE_INCOMPLETE')

    def load(self):
        self.complete = False
        self.campaigns = {}
        clients = self._get('clients', {'FieldNames': ['Login', 'Type']}).get('Clients', [])
        if not any(isinstance(x, dict) and x.get('Login') == 'mymikizol' for x in clients):
            raise SourceError('DIRECT_ACCOUNT_MISMATCH')
        campaigns = self._pages('campaigns', {'SelectionCriteria': {},
            'FieldNames': ['Id', 'Type', 'State'],
            'TextCampaignFieldNames': ['CounterIds', 'PackageBiddingStrategy'],
            'UnifiedCampaignFieldNames': ['CounterIds', 'PackageBiddingStrategy'],
            'CpmBannerCampaignFieldNames': ['CounterIds']}, 'Campaigns')
        strategies = self._pages('strategies', {'SelectionCriteria': {},
            'FieldNames': ['Id', 'CounterIds']}, 'Strategies')
        portfolio = {str(x['Id']): set((x.get('CounterIds') or {}).get('Items', [])) for x in strategies}
        for campaign in campaigns:
            counters = set()
            for part in campaign.values():
                if isinstance(part, dict):
                    counters.update((part.get('CounterIds') or {}).get('Items', []))
                    strategy = (part.get('PackageBiddingStrategy') or {}).get('StrategyId')
                    if strategy is not None:
                        counters.update(portfolio.get(str(strategy), set()))
            self.campaigns[str(campaign['Id'])] = {
                'type': campaign.get('Type', 'UNKNOWN'),
                'main_counter_linked': 64419943 in counters}
        self.complete = True
        return self

    def confirmed(self, identity):
        item = self.campaigns.get(str(identity))
        return bool(self.complete and item and item['main_counter_linked'])
