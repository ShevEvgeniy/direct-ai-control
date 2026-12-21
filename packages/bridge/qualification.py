"""Approved ACC-005.3 workflow policy; no authority to send a conversion."""
import hashlib
import hmac
import re
from collections import Counter
from .__main__ import json_rows
from .config import outside_git
from .core import BUSINESS_RULES, timestamp

POLICY = 'USER_APPROVED_MANUAL_CONVERSION_NEW_DEAL_V1'
OPTIONS = {'relationship': ('NEW', 'EXISTING', 'UNKNOWN'),
           'need': ('NEW', 'ATTACHED', 'CONFLICT', 'UNKNOWN'),
           'origin': ('MIK_AD', 'OTHER', 'UNKNOWN'),
           'recipient': ('MIKIZOL', 'TD_VZTM', 'UNKNOWN'),
           'basis': ('CRM', 'ROISTAT', 'BOTH')}

def reviews(path):
    if path is None:
        return {}
    result = {}
    with outside_git(path).open(encoding='utf-8-sig') as stream:
        for item in json_rows(stream):
            row = dict(item)
            ref = row.pop('ref', None)
            if (not isinstance(ref, str) or not re.fullmatch('[a-f0-9]{32}', ref)
                    or ref in result or row.keys() != OPTIONS.keys()
                    or any(row[k] not in values for k, values in OPTIONS.items())):
                raise ValueError('invalid review')
            result[ref] = row
    return result

def relationship(lead):
    if lead.get('_relationship_schema_confirmed') is not True:
        return 'UNKNOWN', 'CUSTOMER_ENUM_SCHEMA_UNCONFIRMED'
    value = lead.get('UF_CRM_1687436365')
    if str(value) == '1454':
        return 'EXISTING', 'CRM_PRIOR_SHIPMENTS'
    if str(value) == '4540':
        return 'NEW', 'CRM_NO_PRIOR_COOPERATION'
    if str(value) == '1455':
        return 'UNKNOWN', 'PRIOR_CONTACT_WITHOUT_SHIPMENTS'
    return 'UNKNOWN', 'CUSTOMER_RELATIONSHIP_UNPROVEN'

def qualify(events, links, settings, evidence, now, *, links_complete=False, lead_facts=None):
    """Fresh distinct deal means new need under the approved workflow contract.

    Contacts/time alone never establish this; multiple or contradictory links wait.
    """
    counts = Counter(str(d.get('ID')) for deals in links.values() for d in deals)
    lead_facts = lead_facts or {}
    for event in events:
        facts = event.setdefault('business_evidence', {})
        def set_rule(name, value, source):
            event[name] = value
            facts[name] = {'status': {True: 'TRUE', False: 'FALSE', None: 'UNKNOWN'}[value], 'source': source}
        for name in BUSINESS_RULES:
            set_rule(name, None, 'NOT_PROVEN')
        event.pop('transfer_unverified', None)
        key = event.get('request_key')
        segment, segment_source = relationship(lead_facts.get(key, {}))
        meta = event['qualification'] = dict(
            relationship=segment, relationship_source=segment_source,
            origin='MIK_AD' if event.get('paid_origin_proven') is True else 'UNKNOWN',
            origin_business='MIKIZOL' if event.get('business') == 'MIKIZOL' else 'UNKNOWN',
            inquiry_recipient='MIKIZOL' if event.get('business') == 'MIKIZOL' else 'UNKNOWN',
            recipient='UNKNOWN', revenue_recipient='UNKNOWN', revenue='UNKNOWN',
            reason='HISTORY_UNCERTAIN', ref=None, policy=POLICY,
            uniqueness_scope='APPROVED_WORKFLOW_COMPLETE_VISIBLE_LINKS', individual_actor_verified=False)
        if not (event.get('business') == 'MIKIZOL' and event.get('confidence') == 'CONFIRMED'
                and event.get('history_complete') is True and event.get('no_reversal') is True
                and event.get('status') == 'CONVERTED' and type(event.get('entries')) is int
                and event['entries'] == 1):
            continue
        try:
            first, created = timestamp(event['first']), timestamp(event['created'])
        except (KeyError, ValueError, TypeError, OverflowError):
            continue
        if not created <= first < now:
            continue
        set_rule('manager_confirmed', True, POLICY)
        deals = links.get(key, ())
        meta['reason'] = 'NO_VISIBLE_DEAL' if not deals else 'AMBIGUOUS_LINK'
        if not deals:
            identity = '|'.join(('handoff-v2', settings.portal, key, created.isoformat(), first.isoformat()))
            meta['ref'] = hmac.new(settings.secret, identity.encode(), hashlib.sha256).hexdigest()[:32]
            review = evidence.get(meta['ref'], {})
            if review.get('recipient') == 'TD_VZTM':
                meta.update({k: review[k] for k in ('relationship', 'recipient')})
                meta['review_origin_claim'] = review.get('origin', 'UNKNOWN')
                meta['reason'] = 'HANDOFF_LINK_UNPROVEN'
                event['transfer_unverified'] = True
            continue
        valid = []
        for deal in deals:
            did = str(deal.get('ID'))
            if (not re.fullmatch('[1-9][0-9]*', did) or counts[did] != 1
                    or key != 'lead:' + str(deal.get('LEAD_ID'))):
                meta['reason'] = 'INVALID_OR_SHARED_LINK'; valid = []; break
            try:
                born = timestamp(deal.get('DATE_CREATE'))
            except (ValueError, TypeError, OverflowError):
                meta['reason'] = 'DEAL_TIME_UNKNOWN'; valid = []; break
            if born >= now:
                meta['reason'] = 'DEAL_TIME_UNKNOWN'; valid = []; break
            valid.append((deal, born))
        if not valid:
            continue
        set_rule('commercial', True, POLICY + ':VISIBLE_DEAL')
        if len(valid) != 1:
            meta['reason'] = 'MULTIPLE_DEALS_REVIEW_NEEDS'; continue
        deal, born = valid[0]
        category = str(deal.get('CATEGORY_ID'))
        if born < created:
            meta['reason'] = 'EXISTING_DEAL'
            set_rule('unique_request', False, meta['reason']); continue
        # A recipient review is valid only for the observed pipeline as well as
        # the deal link. Moving the same deal invalidates the previous review.
        identity = '|'.join(('v3', settings.portal, key, str(deal['ID']), category,
                             born.isoformat(), first.isoformat()))
        ref = meta['ref'] = hmac.new(settings.secret, identity.encode(), hashlib.sha256).hexdigest()[:32]
        review = evidence.get(ref, {})
        for name in ('relationship', 'recipient'):
            if review.get(name) not in (None, 'UNKNOWN'):
                meta[name] = review[name]
                if name == 'relationship':
                    meta['relationship_source'] = 'EXPLICIT_REVIEW'
        meta['basis'] = review.get('basis', 'NONE')
        meta['review_origin_claim'] = review.get('origin', 'UNKNOWN')
        if category in settings.mik_categories and meta['recipient'] == 'UNKNOWN':
            meta['recipient'] = 'MIKIZOL'
        if review.get('need') in ('ATTACHED', 'CONFLICT'):
            meta['reason'] = review['need']
            set_rule('unique_request', False if review['need'] == 'ATTACHED' else None, meta['reason']); continue
        if category not in settings.mik_categories or meta['recipient'] == 'TD_VZTM':
            verified = (meta['recipient'] == 'TD_VZTM' and meta['origin'] == 'MIK_AD'
                        and review.get('basis') in ('CRM', 'BOTH'))
            if not verified:
                meta['reason'] = 'TRANSFER_ORIGIN_UNPROVEN'
                event['transfer_unverified'] = True
            else:
                meta['transfer_evidence'] = 'VISIBLE_CRM_LINK_PRIOR_PAID_VISIT_AND_REVIEWED_RECIPIENT'
        if born > first:
            meta['reason'] = 'DEAL_CREATED_AFTER_FIRST_CONFIRMATION'; continue
        if links_complete is True:
            if not event.get('transfer_unverified'):
                meta['reason'] = 'NEW_NEED_CRM_POLICY'
            set_rule('unique_request', True, POLICY + ':SINGLE_FRESH_DISTINCT_DEAL')
        elif review.get('need') == 'NEW' and review.get('basis') in ('CRM', 'BOTH'):
            if not event.get('transfer_unverified'):
                meta['reason'] = 'NEW_NEED'
            set_rule('unique_request', True, 'EXPLICIT_SCOPED_CRM_REVIEW')
        else:
            meta['reason'] = 'CHECK_CROSS_LEAD'

def summary(rows):
    def proven(rule):
        return sum(row.get(rule) is True for row in rows)
    return dict(events=len(rows), manager_confirmed=proven('manager_confirmed'),
                commercial=proven('commercial'), unique_request=proven('unique_request'),
                sender_exclusive=proven('sender_exclusive'), never_sent=proven('never_sent'),
                potential=sum(bool(r['business_candidate']) for r in rows),
                technical=sum(bool(r['level1']) for r in rows),
                unambiguous_visits=sum(bool(r['level2']) for r in rows),
                time_window=sum(bool(r['current_time_filter_20d']) for r in rows),
                current=sum(bool(r['business_candidate'] and r['current_time_filter_20d']) for r in rows),
                level3=sum(bool(r['level3']) for r in rows),
                segments=dict(Counter(r['relationship'] for r in rows)),
                recipients=dict(Counter(r['recipient'] for r in rows)),
                unknown_rules={name: sum(r.get(name) is None for r in rows) for name in BUSINESS_RULES},
                reasons=dict(Counter(r['reason'] for r in rows)))
