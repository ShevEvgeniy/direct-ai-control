"""Orchestrate aggregate attribution diagnostics; private row context is discarded."""
from collections import defaultdict

from .attribution_classification import classify, summarize_classifications, status_group, classification_cross
from .attribution_discovery import discover_fields
from .attribution_identifiers import analyze_identifiers, coverage_summary, format_summary
from .attribution_qualified import analyze_qualified, match_candidates
from .link_diagnostics import summarize_links
from .quality_identifiers import CLIENT, code
from .quality_transport import record_id


def analyze_attribution(rows, linked_deals, period_deals, references, samples,
                        lead_fields, deal_fields, period, options, *, legacy_mapping=None,
                        yclid_fields=(), links_complete=False, link_control=None):
    categories = defaultdict(set)
    for deal in linked_deals:
        if deal.get('CATEGORY_ID') is not None:
            categories[record_id(deal.get('LEAD_ID'))].add(str(deal['CATEGORY_ID']))
    classifications = [classify(row, options, deal_categories=categories[record_id(row.get('ID'))],
                                legacy_mapping=legacy_mapping) for row in rows]
    identifiers, states = analyze_identifiers(rows, period, classifications,
        converted_code=options.converted_code, comparison_date=options.comparison_date, yclid_fields=yclid_fields)
    qualified, events = analyze_qualified(rows, samples, states, classifications, linked_deals, period,
                                          options, links_complete=links_complete)
    qualified_indexes = [i for i, row in enumerate(rows) if row.get('STATUS_ID') == options.converted_code]
    qualified['clientid_formats'] = format_summary(states[CLIENT], rows, qualified_indexes, options.converted_code)
    groups = {k: defaultdict(list) for k in ('business_direction', 'contact_channel', 'traffic_source', 'delivery_system', 'source', 'status_group')}
    for i, row in enumerate(rows):
        for dimension in classifications[i]:
            groups[dimension][classifications[i][dimension]['value']].append(i)
        groups['source'][code(row.get('SOURCE_ID'))].append(i)
        groups['status_group'][status_group(row.get('STATUS_ID'), options)['group']].append(i)
    cross = [{'dimension': dimension, 'group': group,
              **coverage_summary(rows, states, indexes, options.converted_code)}
             for dimension, buckets in groups.items() for group, indexes in sorted(buckets.items())]
    proposed = sum(1 for _ in match_candidates(rows, states, classifications, events, options))
    return {'version': 'ACC-003.4.2.1', 'settings': options.public_settings(),
        'identifier_diagnostics': identifiers,
        'field_discovery': discover_fields(lead_fields, 'lead') + discover_fields(deal_fields, 'deal'),
        'requested_but_unavailable_fields': sorted(options.selected_fields - lead_fields.keys()),
        'classification': summarize_classifications(classifications),
        'classification_cross': classification_cross(classifications), 'cross_analysis': cross,
        'qualified': qualified,
        'unresolved_links': summarize_links(period_deals, [*rows, *references], period, link_control),
        'memory_matching_interface': {'potential_candidates': proposed, 'identifier_exported': False,
                                      'counter_values_exported': False, 'external_validation': 'NOT_PERFORMED'},
        'unverified_assumptions': ['FIELD_PURPOSE_REQUIRES_CONFIRMATION', 'FORMAT_IS_NOT_VISITOR_VALIDATION',
            'BUSINESS_RULES_ARE_LOCAL_EVIDENCE_NOT_EXTERNAL_VALIDATION', 'NO_EVENT_COHORT_OUTSIDE_CREATED_LEAD_SCOPE',
            'DATE_MODIFY_IS_NOT_CLIENTID_AUDIT_HISTORY', 'REPETITION_IS_NOT_A_BUSINESS_DUPLICATE',
            'CONVERTED_IS_NOT_A_SALE', 'NO_CONVERSION_UPLOADER_IMPLEMENTED']}
