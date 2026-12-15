"""Aggregate transitions without persisting lead IDs or individual timestamps."""
from collections import Counter
from statistics import median

from .quality_identifiers import code
from .quality_period import parse_time


def analyze_history(samples, targets=(), *, population=0, mode='sample', report_zone=None):
    first, transitions, sequences = Counter(), Counter(), Counter()
    missing = incomplete = known_creation = target_hits = repeated_leads = 0
    observed_hits = 0
    current_mismatches = 0
    elapsed = []
    first_target_dates = Counter()
    for lead, rows, stats in samples:
        created = parse_time(lead.get('DATE_CREATE'))
        known_creation += created is not None
        if not rows:
            missing += 1
        parsed = []
        invalid = False
        for row in rows:
            stamp = parse_time(row.get('CREATED_TIME'))
            status = code(row.get('STATUS_ID', row.get('STAGE_ID')), 'UNSAFE_OR_MISSING_STATUS')
            if stamp is None or status == 'UNSAFE_OR_MISSING_STATUS':
                invalid = True
                continue
            parsed.append((stamp, str(row.get('ID', '')), status, str(row.get('TYPE_ID', ''))))
        parsed.sort(key=lambda item: (item[0], len(item[1]), item[1]))
        prefix_proven = bool(parsed) and parsed[0][3] == '1' and created is not None
        chronology_invalid = any(created and item[0] < created for item in parsed)
        current = code(lead.get('STATUS_ID'), '')
        mismatch = bool(current and parsed and parsed[-1][2] != current)
        current_mismatches += mismatch
        complete = bool(rows) and stats.get('pagination_complete', False) and prefix_proven and not invalid and not chronology_invalid and not mismatch
        incomplete += not complete
        sequence, entered_targets = [], Counter()
        for stamp, _, status, _ in parsed:
            if sequence and sequence[-1] == status:
                continue
            if sequence:
                transitions[sequence[-1] + ' -> ' + status] += 1
            sequence.append(status)
            if status in targets:
                entered_targets[status] += 1
        if sequence:
            first[sequence[0]] += 1
            sequences[' -> '.join(sequence)] += 1
        hits = [item for item in parsed if item[2] in targets]
        observed_hits += bool(hits)
        if hits and complete:
            target_hits += 1
            elapsed.append((hits[0][0] - created).total_seconds())
            first_target_dates[hits[0][0].astimezone(report_zone or created.tzinfo).date().isoformat()] += 1
        repeated_leads += any(count > 1 for count in entered_targets.values())
    return {'mode': mode, 'population': population, 'leads_checked': len(samples),
            'unchecked_leads': max(population - len(samples), 0),
            'target_statuses': list(targets), 'target_analysis': 'CONFIGURED' if targets else 'UNCONFIGURED',
            'creation_date_known': known_creation, 'missing_history': missing,
            'incomplete_history': incomplete, 'first_recorded_statuses': dict(first),
            'current_status_mismatches': current_mismatches,
            'transition_counts': dict(transitions), 'sequence_counts': dict(sequences),
            'first_target_observed': observed_hits, 'first_target_with_complete_history': target_hits,
            'first_target_date_counts': dict(first_target_dates),
            'repeated_target_entry_leads': repeated_leads,
            'seconds_to_first_target': {'count': len(elapsed),
                'min': min(elapsed) if elapsed else None, 'median': median(elapsed) if elapsed else None,
                'max': max(elapsed) if elapsed else None},
            'complete_for_cohort': len(samples) == population and incomplete == 0 and current_mismatches == 0 and mode != 'off'}
