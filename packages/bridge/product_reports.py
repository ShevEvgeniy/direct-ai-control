"""Current-snapshot product aggregates. Never accumulate hourly snapshots."""
import csv
import io
import json
from collections import Counter
from copy import deepcopy

from .products import PRODUCT_FIELDS, UNKNOWN, unknown_products


def unique_cases(cases):
    result = {}
    for case in cases:
        key = case.get('ref')
        if not isinstance(key, str) or not key:
            continue
        if key not in result:
            result[key] = deepcopy(case)
        elif any(result[key].get(k) != case.get(k) for k in PRODUCT_FIELDS):
            held = unknown_products(note='DUPLICATE_CASE_PRODUCT_CONFLICT')
            held.update(product_consistency='CONFLICT', product_confidence='LOW', product_source='REVIEW')
            result[key].update(held)
    return list(result.values())


def product_files(cases, *, run_id, checked, status, mapping_version=None):
    cases = unique_cases(cases)
    versions = {case.get('product_mapping_version', 'UNAVAILABLE') for case in cases}
    version = mapping_version or (next(iter(versions)) if len(versions) == 1 else 'UNAVAILABLE')
    prefix = dict(run_id=run_id, checked=checked, snapshot_status=status,
                  population='CURRENT_OBSERVED_CASES_NOT_CUMULATIVE', product_mapping_version=version)
    def needs(case):
        return (case.get('commercial_need') == 'TRUE'
                and case.get('business_rules', {}).get('unique_request') == 'TRUE')
    def csv_text(rows, columns):
        stream = io.StringIO(newline='')
        fields = tuple(prefix)+tuple(columns)
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow(dict(prefix, **row))
        return stream.getvalue()
    files = {}
    for name, dimension in (('product-summary.csv', None),
                            ('product-channel-matrix.csv', 'channel'),
                            ('product-campaign-matrix.csv', 'campaign')):
        groups = {}
        for case in cases:
            product = case.get('requested_product', UNKNOWN)
            key = (product, str(case.get(dimension) or UNKNOWN)) if dimension else (product,)
            count = groups.setdefault(key, [0, 0])
            count[0] += 1
            count[1] += bool(needs(case))
        rows = []
        for key, (total, commercial) in sorted(groups.items()):
            row = dict(requested_product=key[0], observed_cases=total, commercial_needs=commercial)
            if dimension:
                row[dimension] = key[1]
            rows.append(row)
        files[name] = csv_text(rows, ('requested_product',)+((dimension,) if dimension else ())
                               +('observed_cases', 'commercial_needs'))
    conflicts = [dict(ref=c['ref'], product_consistency=c.get('product_consistency', UNKNOWN),
                      lead_product=c.get('lead_product', UNKNOWN), deal_product=c.get('deal_product', UNKNOWN),
                      deal_products=json.dumps(c.get('deal_products', [])),
                      product_source=c.get('product_source', 'NONE'),
                      product_notes=json.dumps(c.get('product_notes', []))) for c in cases
                 if c.get('product_consistency') in ('CONFLICT', 'UNMAPPED') or c.get('product_source') == 'REVIEW']
    files['product-conflicts.csv'] = csv_text(conflicts, (
        'ref', 'product_consistency', 'lead_product', 'deal_product', 'deal_products',
        'product_source', 'product_notes'))
    counts = Counter(c.get('product_consistency', 'UNKNOWN') for c in cases)
    rows = [dict(metric='OBSERVED_CASES', count=len(cases), denominator=len(cases))]
    for state in ('MATCH', 'LEAD_ONLY', 'DEAL_ONLY', 'CONFLICT', 'UNKNOWN', 'UNMAPPED'):
        rows.append(dict(metric=state, count=counts[state], denominator=len(cases)))
    for field in ('lead_product', 'deal_product', 'requested_product', 'advertised_product',
                  'landing_product', 'sold_product'):
        rows.append(dict(metric=field+'_KNOWN', count=sum(c.get(field, UNKNOWN) != UNKNOWN for c in cases),
                         denominator=len(cases)))
    files['product-coverage.csv'] = csv_text(rows, ('metric', 'count', 'denominator'))
    return files
