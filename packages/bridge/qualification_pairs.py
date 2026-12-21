"""Privacy-preserving comparison of related contacts; not a contact deduplicator."""
import hashlib
import hmac
import itertools
import re
from .core import timestamp, valid_client_id
from .sources import SourceError

def _alias(settings, key):
    return 'CASE-' + hmac.new(settings.secret, key.encode(), hashlib.sha256).hexdigest()[:16]

def _identifiers(row):
    values = {}
    for field in ('PHONE', 'EMAIL'):
        found = set()
        for item in row.get(field) or ():
            value = item.get('VALUE') if isinstance(item, dict) else None
            if not isinstance(value, str):
                continue
            if field == 'EMAIL':
                value = value.strip().casefold()
                if re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', value):
                    found.add(value)
            else:
                value = re.sub(r'[\s()+.-]', '', value)
                if len(value) == 11 and value.isdigit() and value[0] in '78':
                    found.add('7' + value[1:])
        values[field] = found
    cid = row.get('UF_CRM_LEAD_YM_UID')
    values['CLIENTID'] = {cid} if valid_client_id(cid) else set()
    for key in ('COMPANY_ID', 'CONTACT_ID'):
        values[key] = {str(row[key])} if row.get(key) and str(row[key]) != '0' else set()
    return values

def audit_pairs(snapshot, crm, settings, diagnostics):
    leads = {str(row['ID']): row for row, group in snapshot.source
             if group['business_direction']['value'] == 'MIKIZOL'}
    ids = sorted(leads, key=int)
    joined = {}
    for offset in range(0, len(ids), 50):
        batch = ids[offset:offset+50]
        rows = crm._read('qualification_contact_comparison', 'crm.lead.list', {
            'filter': {'@ID': batch},
            'select': ['ID', 'PHONE', 'EMAIL', 'COMPANY_ID', 'CONTACT_ID'],
            'order': {'ID': 'ASC'}}, len(batch))
        if {str(row.get('ID')) for row in rows} != set(batch):
            raise SourceError('PAIR_SCOPE_INCOMPLETE')
        for row in rows:
            joined[str(row['ID'])] = dict(leads[str(row['ID'])], **row)
    facts = {key: _identifiers(row) for key, row in joined.items()}
    diagnostic = {row['case_ref']: row for row in diagnostics}
    pairs = []
    for left, right in itertools.combinations(ids, 2):
        common = [key for key in facts[left] if facts[left][key] & facts[right][key]]
        if not common:
            continue
        lkey, rkey = 'lead:' + left, 'lead:' + right
        lref, rref = _alias(settings, lkey), _alias(settings, rkey)
        ld = {str(row['ID']) for row in snapshot.links.get(lkey, ())}
        rd = {str(row['ID']) for row in snapshot.links.get(rkey, ())}
        distinct = bool(ld and rd and not ld & rd)
        both_new = (diagnostic.get(lref, {}).get('unique_request') is True
                    and diagnostic.get(rref, {}).get('unique_request') is True)
        pairs.append({'left': lref, 'right': rref, 'matching_dimensions': common,
                      'left_status': joined[left].get('STATUS_ID'),
                      'right_status': joined[right].get('STATUS_ID'),
                      'left_visible_deals': len(ld), 'right_visible_deals': len(rd),
                      'left_unique_request': diagnostic.get(lref, {}).get('unique_request'),
                      'right_unique_request': diagnostic.get(rref, {}).get('unique_request'),
                      'interval_days': abs((timestamp(joined[left]['DATE_CREATE']) -
                                           timestamp(joined[right]['DATE_CREATE'])).total_seconds()) / 86400,
                      'distinct_visible_deals': distinct,
                      'same_visible_deal': bool(ld & rd),
                      'classification': 'NEW_COMMERCIAL_REQUESTS_BY_APPROVED_POLICY'
                          if distinct and both_new else 'RELATED_CONTACTS_REVIEW',
                      'automatic_merge': False})
    return {'leads': len(leads), 'pairs': pairs,
            'scope': 'FIXED_CREATION_COHORT; DOES_NOT_PROVE_ABSENCE_OF_EXTERNAL_DUPLICATES'}
