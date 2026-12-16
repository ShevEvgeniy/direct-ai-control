"""Read only preclassified CRM histories, match against local visit evidence."""
from collections import Counter
from .adapter import from_crm
from .core import run, timestamp
from packages.connectors.bitrix24.attribution_qualified import qualification_events
from packages.connectors.bitrix24.quality_transport import record_id


def rehearse(source, reader, review_for, visits_for, *, complete, now, **journal):
    """source yields (minimal lead, classification) from the scoped ACC-003 adapter.
    visits_for returns all plausible visit matches, preserving ambiguity.
    """
    if complete is not True or now.utcoffset() is None:
        raise ValueError('incomplete source or invalid time')
    excluded = Counter()
    batch = []
    seen = set()
    for lead, classification in source:
        group = classification.get('business_direction', {})
        if group.get('value') != 'MIKIZOL' or group.get('confidence') != 'CONFIRMED':
            excluded['OUT_OF_SCOPE'] += 1
            continue
        key = record_id(lead.get('ID'))
        if not key or key in seen:
            raise ValueError('missing or duplicate lead')
        seen.add(key)
        if lead.get('STATUS_ID') != 'CONVERTED':
            excluded['NOT_CURRENTLY_QUALIFIED'] += 1
            continue
        rows, stats = reader.read('crm.stagehistory.list', {
            'entityTypeId': 1, 'filter': {'OWNER_ID': key, '<=CREATED_TIME': now.isoformat()},
            'order': {'ID': 'ASC'},
            'select': ['ID', 'TYPE_ID', 'OWNER_ID', 'STATUS_ID', 'CREATED_TIME']
        }, 500, result_key='items')
        if (stats.get('pagination_complete') is not True or stats.get('duplicate_ids')
                or stats.get('status') in ('PARTIAL', 'ERROR')
                or any(record_id(r.get('OWNER_ID')) != key or
                       timestamp(r['CREATED_TIME']) > now for r in rows)):
            raise ValueError('unsafe history snapshot')
        history = qualification_events(lead, rows, stats, 'CONVERTED')
        review = review_for(lead, history)
        matches = list(visits_for(lead, history)) if history['first_confirmed'] else []
        visit = matches[0] if len(matches) == 1 else {}
        batch.append(from_crm(lead, classification, history, review, visit))
    report = run(batch, now=now, **journal)
    report['excluded_before_history'] = dict(excluded)
    report['source_rows'] = report['rows'] + sum(excluded.values())
    return report
