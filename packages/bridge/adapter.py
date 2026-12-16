"""Join ACC-003 history evidence to locally reviewed request and visit evidence."""
from datetime import timedelta


def window(previous_end, now, reconcile=False):
    if previous_end.utcoffset() is None or now.utcoffset() is None or now < previous_end:
        raise ValueError('invalid checkpoint')
    return (min(previous_end, now - timedelta(days=21)) if reconcile
            else previous_end - timedelta(hours=48), now)


def from_crm(lead, classification, history, review, visit):
    business = classification.get('business_direction', {})
    if business.get('value') != 'MIKIZOL' or business.get('confidence') != 'CONFIRMED':
        return {}
    first = history.get('first_confirmed')
    return dict(
        business=business['value'], confidence=business['confidence'],
        request_key=review.get('request_key'), status=lead.get('STATUS_ID'),
        entries=history.get('entries_observed'), history_complete=history.get('complete'),
        no_reversal=(history.get('exits_observed') == 0
                     if history.get('complete') is True
                     and type(history.get('exits_observed')) is int else None),
        first=first.isoformat() if first else None, created=lead.get('DATE_CREATE'),
        client_id=lead.get('UF_CRM_LEAD_YM_UID'), visit_client_id=visit.get('client_id'),
        counter=visit.get('counter'), visit=visit.get('time'),
        unambiguous_visit=visit.get('unambiguous'),
        **{k: review.get(k) for k in ('manager_confirmed', 'commercial', 'unique_request',
                                      'sender_exclusive', 'never_sent')})


def tick(fetch, checkpoint, now, *, reconcile=False, **journal):
    """One scheduler tick. fetch returns (reviewed rows, pagination_complete)."""
    from .core import run
    lower, upper = window(checkpoint.load(), now, reconcile)
    rows, complete = fetch(lower, upper)
    if complete is not True:
        raise ValueError('partial snapshot')
    # Persist the authoritative checkpoint in the same transaction as decisions/events.
    report = run(rows, now=upper, checkpoint_upper=upper.isoformat(), **journal)
    checkpoint.advance(upper)
    return report
