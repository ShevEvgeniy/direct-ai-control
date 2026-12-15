"""Technical qualified-candidate cohorts. No claim of an advertising conversion."""
from collections import Counter
from dataclasses import dataclass, field
import math

from .attribution_classification import domain, status_group, summarize_classifications, classification_cross
from .attribution_identifiers import coverage_summary, frequency_summary, percent
from .quality_identifiers import CLIENT, ROISTAT, code
from .quality_period import parse_time
from .quality_transport import record_id


def quantile(values, probability):
    if not values: return None
    ordered = sorted(values)
    index = (len(ordered) - 1) * probability
    low, high = math.floor(index), math.ceil(index)
    return ordered[low] + (ordered[high] - ordered[low]) * (index - low)


def qualification_events(lead, rows, stats, converted_code):
    created = parse_time(lead.get('DATE_CREATE'))
    parsed = []
    malformed = False
    for row in rows:
        stamp = parse_time(row.get('CREATED_TIME'))
        status = code(row.get('STATUS_ID', row.get('STAGE_ID')), '')
        if stamp is None or not status:
            malformed = True
            continue
        parsed.append((stamp, str(row.get('ID', '')), status, str(row.get('TYPE_ID', ''))))
    parsed.sort(key=lambda item: (item[0], len(item[1]), item[1]))
    compressed = []
    for event in parsed:
        if not compressed or compressed[-1][2] != event[2]: compressed.append(event)
    hits = [event for event in compressed if event[2] == converted_code]
    exits = sum(left[2] == converted_code and right[2] != converted_code for left, right in zip(compressed, compressed[1:]))
    current = code(lead.get('STATUS_ID'), '')
    complete = bool(parsed) and stats.get('pagination_complete', False) and not stats.get('duplicate_ids', 0) and parsed[0][3] == '1' and created is not None and not malformed
    complete = complete and not any(event[0] < created for event in parsed) and (not current or parsed[-1][2] == current)
    return {'complete': bool(complete), 'missing': not rows, 'entries_observed': len(hits),
            'repeat_entries_observed': max(0, len(hits) - 1), 'exits_observed': exits,
            'first_observed': hits[0][0] if hits else None,
            'first_confirmed': hits[0][0] if hits and complete else None,
            'delay_seconds': (hits[0][0] - created).total_seconds() if hits and complete else None}


@dataclass(frozen=True)
class MemoryMatchCandidate:
    visitor_identifier: str = field(repr=False)
    identifier_type: str
    request_created: object = field(repr=False)
    first_confirmation: object = field(repr=False)
    source: str = field(repr=False)
    website_domain: str | None = field(repr=False)
    counter_hint: object = field(repr=False)
    identifier_quality: str = 'SYNTACTIC_ONLY'
    counter_basis: str = 'UNKNOWN'
    validity: str = 'UNKNOWN'


def match_candidates(rows, states, classifications, events, options):
    """In-memory interface for ACC-003.6. No export or network implementation."""
    for i, row in enumerate(rows):
        business = classifications[i]['business_direction']
        first = events.get(record_id(row.get('ID')), {}).get('first_confirmed')
        if business['value'] != 'MIKIZOL' or business['confidence'] != 'CONFIRMED' or first is None:
            continue
        state = states[CLIENT][i] if states[CLIENT][i].acceptable else states['YCLID'][i]
        if not state.acceptable or not state.accepted_values: continue
        hints = options.business_mapping.get('counter_hints', {}).get('MIKIZOL', {})
        domains = [domain(row.get(condition['field'])) for rule in options.business_mapping.get('rules', [])
                   if rule['dimension'] == 'business_direction' and rule.get('confirmed')
                   for condition in rule['conditions'] if condition.get('op') == 'domain']
        known_domains = set(value for value in domains if value)
        yield MemoryMatchCandidate(state.accepted_values[0],
            'CLIENT_ID' if states[CLIENT][i].acceptable else 'YCLID', parse_time(row.get('DATE_CREATE')), first,
            code(row.get('SOURCE_ID')), next(iter(known_domains)) if len(known_domains) == 1 else None,
            hints.get('counter'), counter_basis='LOCAL_CONFIRMED_BUSINESS_RULE' if hints.get('counter') else 'UNKNOWN')


def analyze_qualified(rows, samples, states, classifications, linked_deals, period, options, *, links_complete=False):
    target = options.converted_code
    events = {record_id(lead.get('ID')): qualification_events(lead, history, stats, target)
              for lead, history, stats in samples if record_id(lead.get('ID'))}
    current = [i for i, row in enumerate(rows) if row.get('STATUS_ID') == target]
    observed = [i for i, row in enumerate(rows) if events.get(record_id(row.get('ID')), {}).get('entries_observed', 0)]
    first_proven = [i for i in observed if events[record_id(rows[i].get('ID'))]['first_confirmed'] is not None]
    delay = [events[record_id(rows[i].get('ID'))]['delay_seconds'] for i in first_proven]
    by_lead = Counter(record_id(deal.get('LEAD_ID')) for deal in linked_deals if record_id(deal.get('LEAD_ID')))
    confirmed_mik = lambda i: classifications[i]['business_direction']['value'] == 'MIKIZOL' and classifications[i]['business_direction']['confidence'] == 'CONFIRMED'
    acceptable = lambda i: states[CLIENT][i].acceptable or states['YCLID'][i].acceptable
    mapped_groups = Counter(status_group(row.get('STATUS_ID'), options)['group'] for row in rows)
    event_period = [i for i in first_proven if period.start <= events[record_id(rows[i].get('ID'))]['first_confirmed'] < period.end]
    result = {'definition': 'TECHNICAL_CANDIDATE_NOT_A_SALE_OR_CONFIRMED_AD_CONVERSION',
        'converted_code': target, 'current_converted': len(current), 'ever_reached_observed': len(observed),
        'first_achievements_with_complete_history': len(first_proven),
        'repeat_entries_observed': sum(v['repeat_entries_observed'] for v in events.values()),
        'leads_with_repeat_entries': sum(v['repeat_entries_observed'] > 0 for v in events.values()),
        'subsequent_exits_observed': sum(v['exits_observed'] for v in events.values()),
        'history_checked': len(events), 'history_unchecked': max(len(rows) - len(events), 0),
        'incomplete_checked_histories': sum(not v['complete'] for v in events.values()),
        'current_history_checked': sum(record_id(rows[i].get('ID')) in events for i in current),
        'current_history_unchecked': sum(record_id(rows[i].get('ID')) not in events for i in current),
        'current_incomplete_checked_histories': sum(not events[record_id(rows[i].get('ID'))]['complete'] for i in current
                                                   if record_id(rows[i].get('ID')) in events),
        'cohort_by_creation': {'records': len(rows), 'current_converted': len(current), 'period': period.as_dict()},
        'cohort_by_first_confirmation': {'records_observed': len(event_period),
            'scope': 'ONLY_HISTORY_CHECKED_LEADS_FROM_CREATION_COHORT', 'population_complete': False},
        'confirmation_delay': {'records': len(delay), 'median_seconds': quantile(delay, .5),
            'p75_seconds': quantile(delay, .75), 'p90_seconds': quantile(delay, .9),
            'quantile_method': 'LINEAR_INTERPOLATION_AT_P_TIMES_N_MINUS_ONE'},
        'current_coverage': coverage_summary(rows, states, current, target),
        'current_classifications': summarize_classifications([classifications[i] for i in current]),
        'current_classification_cross': classification_cross([classifications[i] for i in current]),
        'current_identifier_frequency': {name: frequency_summary([value[i] for i in current], [rows[i] for i in current], target)
                                         for name, value in states.items()},
        'status_group_counts': dict(mapped_groups),
        'current_linked_deals': {'leads_with_observed_deals': sum(by_lead[record_id(rows[i].get('ID'))] > 0 for i in current),
            'observed_deals': sum(by_lead[record_id(rows[i].get('ID'))] for i in current),
            'complete': links_complete},
        'mikizol_current_qualified_acceptable_identifier': sum(confirmed_mik(i) and acceptable(i) for i in current),
        'mikizol_historical_qualified_acceptable_identifier': sum(confirmed_mik(i) and acceptable(i) for i in first_proven),
        'validity': 'UNKNOWN', 'unknown_business_does_not_default_to_mikizol': True}
    return result, events
