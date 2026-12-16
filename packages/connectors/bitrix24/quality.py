"""ACC-003.4 collection and aggregate projection; no execution on import."""
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import math
import uuid

from .client import APIError, Client
from .config import ConfigError
from .field_mapper import groups
from .quality_history import analyze_history
from .quality_identifiers import CHANNELS, CLIENT, ROISTAT, UTM, analyze_identifiers, code
from .quality_period import parse_time
from .quality_transport import Reader, record_id, safe_error
from .link_diagnostics import id_filter, control_links


@dataclass(frozen=True)
class QualityOptions:
    lead_limit: int = 100
    deal_limit: int = 100
    dictionary_limit: int = 5000
    history_record_limit: int = 500
    history_leads: int = 10
    history_mode: str = 'sample'
    max_requests: int = 500
    max_pages: int = 200
    min_interval: float = 0.5
    target_statuses: tuple = ()
    source_mapping: dict = field(default_factory=dict)
    yclid_fields: tuple = ()

    def __post_init__(self):
        for value, maximum in ((self.lead_limit, 5000), (self.deal_limit, 10000),
                               (self.dictionary_limit, 20000), (self.history_record_limit, 5000),
                               (self.history_leads, 5000), (self.max_requests, 20000), (self.max_pages, 1000)):
            if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= maximum:
                raise ConfigError('INVALID_QUALITY_LIMIT')
        if self.history_mode not in ('off', 'sample', 'full') or not 0 <= self.min_interval <= 60:
            raise ConfigError('INVALID_HISTORY_MODE_OR_INTERVAL')
        if not isinstance(self.source_mapping, dict) or any(
                code(k, '') != k or not isinstance(v, str) or v not in CHANNELS for k, v in self.source_mapping.items()):
            raise ConfigError('INVALID_SOURCE_MAPPING')
        if any(not isinstance(k, str) or code(k, '') != k for k in (*self.target_statuses, *self.yclid_fields)):
            raise ConfigError('INVALID_FIELD_OR_STATUS_CODE')


def estimate_requests(leads, deals, options, *, categories=2, dictionary_rows=50):
    """Illustrative planning envelope; unknown linked deals/history can exceed estimates."""
    if any(not isinstance(v, int) or v < 0 for v in (leads, deals, categories, dictionary_rows)):
        raise ConfigError('INVALID_ESTIMATE')
    pages = lambda records: max(1, math.ceil(records / 50))
    batches = math.ceil(leads / 50)
    base = 4 + 1 + (2 + max(categories, 1)) * pages(dictionary_rows)
    history = 0 if options.history_mode == 'off' else (leads if options.history_mode == 'full' else min(leads, options.history_leads))
    low = base + pages(leads) + pages(deals) + max(batches, pages(deals) if leads else 0) + history
    high = base + pages(leads) + pages(deals) + (batches + pages(deals) if leads else 0) + math.ceil(deals / 50) + history
    return {'leads_assumed': leads, 'deals_assumed': deals, 'categories_assumed': categories,
            'dictionary_rows_per_type_assumed': dictionary_rows,
            'history_leads': history, 'history_pages_per_lead_assumed': 1,
            'requests_without_retries_lower_estimate': low,
            'requests_without_retries_upper_estimate': high,
            'hard_http_attempt_budget': options.max_requests,
            'additional_history_pages_up_to': history * max(0, math.ceil(options.history_record_limit / 50) - 1),
            'assumptions': ['PAGE_SIZE_50', 'LINKED_DEAL_COUNT_ASSUMED_EQUAL_TO_PERIOD_DEALS',
                            'ONE_HISTORY_PAGE_PER_LEAD', 'REFERENCED_LEAD_LOOKUPS_UP_TO_DEAL_COUNT',
                            'NOT_A_GUARANTEE_OR_FULL_COHORT_PROOF']}


SAFE_NAMES = frozenset(('Не обработан', 'Квалификация', 'Недозвон', 'Пропущенный',
    'Потенциальный ЛИД', 'Завершение обработки', 'В работе', 'Успешно', 'Неуспешно',
    'New', 'In progress', 'Deal successful', 'Deal failed', 'E-mail', 'Email', 'Phone', 'Звонок'))


def safe_name(raw, technical):
    # Arbitrary CRM names can include a person's name, phone or email. Do not persist them.
    return raw if isinstance(raw, str) and raw in SAFE_NAMES else 'Код ' + technical


def field_catalog(fields, entity):
    result = []
    for key, meta in fields.items():
        technical = code(key, '')
        if not technical or not isinstance(meta, dict):
            continue
        kind = meta.get('type')
        result.append({'entity': entity, 'field': technical, 'name': 'Поле ' + technical,
                       'type': kind if kind in ('string', 'integer', 'double', 'boolean', 'datetime',
                            'date', 'enumeration', 'crm_status', 'crm', 'file', 'url', 'address', 'money') else 'UNKNOWN',
                       **{flag: meta.get(flag) if isinstance(meta.get(flag), bool) else None
                          for flag in ('isRequired', 'isMultiple', 'isReadOnly', 'isImmutable')}})
    return result


def link_statistics(leads, linked_deals, period_deals, reference_leads, period, *, complete_a, complete_b):
    lead_ids = {record_id(row.get('ID')) for row in leads} - {None}
    references = {record_id(row.get('ID')): row for row in [*leads, *reference_leads] if record_id(row.get('ID'))}
    counts = {key: 0 for key in lead_ids}
    for row in linked_deals:
        lead_id = record_id(row.get('LEAD_ID'))
        if lead_id in counts:
            counts[lead_id] += 1
    with_lead = outside = unresolved = within_not_sampled = 0
    source_counts = {}
    related = set()
    for row in period_deals:
        lead_id = record_id(row.get('LEAD_ID'))
        if lead_id is None:
            continue
        with_lead += 1
        related.add(lead_id)
        reference = references.get(lead_id)
        created = parse_time(reference.get('DATE_CREATE')) if reference else None
        if created is None:
            unresolved += 1
        elif not period.start <= created < period.end:
            outside += 1
        elif lead_id not in lead_ids:
            within_not_sampled += 1
        source = code(reference.get('SOURCE_ID'), 'UNRESOLVED_SOURCE') if reference else 'UNRESOLVED_SOURCE'
        source_counts[source] = source_counts.get(source, 0) + 1
    return {'cohort_a': {'leads': len(lead_ids), 'linked_deals_observed': len(linked_deals),
                'leads_without_observed_deals': sum(v == 0 for v in counts.values()),
                'leads_with_one_observed_deal': sum(v == 1 for v in counts.values()),
                'leads_with_multiple_observed_deals': sum(v > 1 for v in counts.values()),
                'unique_linked_leads': sum(v > 0 for v in counts.values()),
                'complete': complete_a,
                'absence_is_proven_only_when_complete': True},
            'cohort_b': {'deals': len(period_deals), 'deals_with_lead_id': with_lead,
                'deals_without_lead_id': len(period_deals) - with_lead,
                'deals_linked_to_leads_outside_period': outside,
                'deals_with_unresolved_lead_period': unresolved,
                'deals_linked_to_period_leads_not_in_sample': within_not_sampled,
                'unique_related_leads': len(related), 'complete': complete_b and unresolved == 0,
                'source_distribution': source_counts}}


def collect_quality(config, period, options=None, *, client=None, now=None, attribution=None):
    options = options or QualityOptions()
    as_of = now or datetime.now(timezone.utc)
    if as_of.utcoffset() is None:
        raise ConfigError('NAIVE_DIAGNOSTIC_TIME')
    if period.end > as_of:
        raise ConfigError('PERIOD_NOT_FINISHED')
    if attribution and attribution.comparison_date:
        from datetime import date
        if not period.start.date() < date.fromisoformat(attribution.comparison_date) < period.end.date():
            raise ConfigError('INVALID_COMPARISON_DATE')
    serialized_options = asdict(options)
    for key in ('target_statuses', 'yclid_fields'):
        serialized_options[key] = list(serialized_options[key])
    result = {'run_id': str(uuid.uuid4()), 'timestamp': as_of.isoformat(), 'as_of': as_of.isoformat(),
              'status': 'WAITING_FOR_CREDENTIALS', 'period': period.as_dict(), 'limits': serialized_options,
              'pagination': {}, 'methods': {}, 'fields': [], 'dictionaries': {}, 'data_quality': {},
              'request_estimate': estimate_requests(options.lead_limit, options.deal_limit, options),
              'limitations': ['READ_ONLY_NO_CONVERSION_UPLOAD', 'SYNTACTIC_CHECK_IS_NOT_VISITOR_VALIDATION',
                  'IDENTIFIER_MATCH_IS_NOT_BUSINESS_DUPLICATE', 'CRM_NAMES_REDACTED_UNLESS_SAFE_ALLOWLIST',
                  'NO_TIMELINE_OR_PERSONAL_DATA_MATCHING', 'NO_TARGET_BUSINESS_MEANING_ASSIGNED',
                  'ROISTAT_ALONE_IS_NOT_METRICA_ATTRIBUTION', 'NO_SNAPSHOT_ISOLATION_ACROSS_CRM_REQUESTS']}
    if not config.webhook:
        return result
    if not config.enabled:
        result['status'] = 'DISABLED'
        return result
    client = client or Client(config, extra_read_methods=('crm.category.list',),
                             max_requests=options.max_requests, min_interval=options.min_interval)
    reader = Reader(client, options.max_requests, options.max_pages)

    def single(method, params=None, metadata=False):
        try:
            value = reader.call(method, params)['result']
            if metadata and (not isinstance(value, dict) or any(not isinstance(v, dict) for v in value.values())):
                raise APIError('INVALID_METADATA')
            result['methods'][method] = {'status': 'AVAILABLE'}
            return value
        except APIError as exc:
            result['methods'][method] = {'status': 'ERROR', 'error': safe_error(exc)}
            return {} if metadata else None

    def read(label, method, params, limit, **kwargs):
        rows, stats = reader.read(method, params, limit, **kwargs)
        result['pagination'][label] = stats
        return rows

    for method in ('profile', 'scope'):
        single(method)
    lead_fields = single('crm.lead.fields', metadata=True)
    deal_fields = single('crm.deal.fields', metadata=True)
    result['fields'] = field_catalog(lead_fields, 'lead') + field_catalog(deal_fields, 'deal')
    result['field_counts'] = {'lead': len(lead_fields), 'deal': len(deal_fields)}
    for label, entity in (('lead_statuses', 'STATUS'), ('lead_sources', 'SOURCE')):
        rows = read(label, 'crm.status.list', {'filter': {'ENTITY_ID': entity}, 'order': {'ID': 'ASC'}}, options.dictionary_limit)
        result['dictionaries'][label] = project_statuses(rows)
    categories = read('deal_categories', 'crm.category.list', {'entityTypeId': 2},
                      options.dictionary_limit, result_key='categories', id_field='id', paginated=False)
    result['dictionaries']['deal_categories'] = [
        {'code': code(row.get('id')), 'name': safe_name(row.get('name'), code(row.get('id')))} for row in categories]
    category_codes = {code(row.get('id')) for row in categories if code(row.get('id'), '').isdigit()} | {'0'}
    stages = []
    for category in sorted(category_codes, key=int):
        entity = 'DEAL_STAGE' if category == '0' else 'DEAL_STAGE_' + category
        rows = read('deal_stages_' + category, 'crm.status.list',
                    {'filter': {'ENTITY_ID': entity}, 'order': {'ID': 'ASC'}}, options.dictionary_limit)
        stages.extend(dict(item, category=category) for item in project_statuses(rows))
    result['dictionaries']['deal_stages'] = stages
    known_status_codes = {r['code'] for r in result['dictionaries']['lead_statuses']}
    result['target_statuses_missing_from_dictionary'] = sorted(set(options.target_statuses) - known_status_codes)
    result['data_quality']['target_statuses_not_resolved'] = len(result['target_statuses_missing_from_dictionary'])
    candidates = groups(lead_fields)
    yclid_fields = tuple(sorted(set(options.yclid_fields) | set(candidates['yclid'])))
    selected = {'ID', 'DATE_CREATE', 'DATE_MODIFY', 'STATUS_ID', 'SOURCE_ID', 'TRACKING_SOURCE_ID',
                CLIENT, ROISTAT, *UTM, 'COMMENTS', 'SOURCE_DESCRIPTION', *yclid_fields}
    if attribution:
        selected.update(attribution.selected_fields)
    # Ask only for documented fields; absent fields remain unknown in analysis.
    lead_select = sorted(selected & lead_fields.keys()) if lead_fields else ['ID', 'DATE_CREATE', 'STATUS_ID', 'SOURCE_ID']
    leads = read('leads', 'crm.lead.list', {'filter': period.crm_filter(), 'order': {'ID': 'ASC'},
                                         'select': lead_select}, options.lead_limit)
    leads = scope_rows(leads, period, result['data_quality'], 'leads')
    deal_select = ['ID', 'LEAD_ID', 'DATE_CREATE', 'CATEGORY_ID', 'STAGE_ID']
    deals = read('period_deals', 'crm.deal.list', {'filter': period.crm_filter(), 'order': {'ID': 'ASC'},
                                                'select': deal_select}, options.deal_limit)
    deals = scope_rows(deals, period, result['data_quality'], 'deals')
    lead_ids = sorted({record_id(row.get('ID')) for row in leads} - {None}, key=int)
    linked = []
    for index in range(0, len(lead_ids), 50):
        remaining = options.deal_limit - len(linked)
        if remaining <= 0:
            result['data_quality']['linked_deal_batches_skipped_by_limit'] = (len(lead_ids) - index + 49) // 50
            break
        linked.extend(read(f'linked_deals_batch_{index // 50 + 1}', 'crm.deal.list',
            {'filter': {'LEAD_ID': lead_ids[index:index + 50], '<=DATE_CREATE': as_of.isoformat()},
             'select': deal_select, 'order': {'ID': 'ASC'}}, remaining))
    linked, link_duplicates = unique_rows(linked)
    linked_wrong_owner = sum(record_id(row.get('LEAD_ID')) not in lead_ids for row in linked)
    linked_future = sum(parse_time(row.get('DATE_CREATE')) is None or parse_time(row.get('DATE_CREATE')) > as_of for row in linked)
    result['data_quality'].update(linked_deal_cross_batch_duplicates=link_duplicates,
                                 linked_deal_wrong_owner=linked_wrong_owner, linked_deal_invalid_date=linked_future)
    linked = [r for r in linked if record_id(r.get('LEAD_ID')) in lead_ids and
              parse_time(r.get('DATE_CREATE')) is not None and parse_time(r.get('DATE_CREATE')) <= as_of]
    referenced_ids = sorted({record_id(row.get('LEAD_ID')) for row in deals} - set(lead_ids) - {None}, key=int)
    references = []
    for index in range(0, min(len(referenced_ids), options.lead_limit), 50):
        batch = referenced_ids[index:min(index + 50, options.lead_limit)]
        references.extend(read(f'referenced_leads_batch_{index // 50 + 1}', 'crm.lead.list',
            {'filter': id_filter(batch), 'select': ['ID', 'DATE_CREATE', 'SOURCE_ID'], 'order': {'ID': 'ASC'}}, len(batch)))
    result['data_quality']['unexpected_reference_leads'] = sum(record_id(r.get('ID')) not in referenced_ids for r in references)
    references = [r for r in references if record_id(r.get('ID')) in referenced_ids]
    link_control = None
    if attribution and attribution.link_control_limit:
        remaining_ids = [key for key in referenced_ids if key not in {record_id(row.get('ID')) for row in references}]
        controlled, link_control = control_links(reader, remaining_ids, period, attribution.link_control_limit)
        references, _ = unique_rows([*references, *controlled])
        result['data_quality']['link_control_errors'] = sum(link_control['errors'].values())
        result['data_quality']['link_control_filter_mismatch'] = link_control['states']['FILTER_MISMATCH']
    result['data_quality']['referenced_leads_skipped_by_limit'] = max(0, len(referenced_ids) - options.lead_limit)
    result.update(analyze_identifiers(leads, lead_fields, period, options.source_mapping,
        [r['code'] for r in result['dictionaries']['lead_sources']], yclid_fields,
        metadata_available=result['methods']['crm.lead.fields']['status'] == 'AVAILABLE'))
    result['identifier_candidates'] = {'clientid': [CLIENT] if CLIENT in lead_fields else [],
                                      'roistat': [ROISTAT] if ROISTAT in lead_fields else [],
                                      'yclid': [code(f) for f in yclid_fields]}
    a_complete = complete_stats(result, ('leads', 'linked_deals_batch_')) and not any(result['data_quality'].values())
    b_complete = complete_stats(result, ('period_deals', 'referenced_leads_batch_')) and not any(result['data_quality'].values())
    result['lead_deal_links'] = link_statistics(leads, linked, deals, references, period,
                                               complete_a=a_complete, complete_b=b_complete)
    result['data_quality']['unresolved_lead_period_for_deals'] = result['lead_deal_links']['cohort_b']['deals_with_unresolved_lead_period']
    samples = []
    selected_history = leads if options.history_mode == 'full' else leads[:options.history_leads] if options.history_mode == 'sample' else []
    result['history_request_estimate'] = {'selected_leads': len(selected_history),
        'minimum_queries': len(selected_history),
        'maximum_pages_by_record_limit': len(selected_history) * math.ceil(options.history_record_limit / 50)}
    for index, lead in enumerate(selected_history, 1):
        lead_id = record_id(lead.get('ID'))
        if lead_id is None:
            continue
        rows = read(f'history_sample_{index}', 'crm.stagehistory.list', {'entityTypeId': 1,
            'filter': {'OWNER_ID': lead_id, '<=CREATED_TIME': as_of.isoformat()}, 'order': {'ID': 'ASC'},
            'select': ['ID', 'TYPE_ID', 'OWNER_ID', 'STATUS_ID', 'CREATED_TIME']}, options.history_record_limit, result_key='items')
        wrong_owner = sum(record_id(r.get('OWNER_ID')) != lead_id for r in rows)
        future = sum(parse_time(r.get('CREATED_TIME')) is not None and parse_time(r.get('CREATED_TIME')) > as_of for r in rows)
        result['data_quality']['history_wrong_owner'] = result['data_quality'].get('history_wrong_owner', 0) + wrong_owner
        result['data_quality']['history_after_as_of'] = result['data_quality'].get('history_after_as_of', 0) + future
        if wrong_owner or future:
            result['pagination'][f'history_sample_{index}']['pagination_complete'] = False
        rows = [r for r in rows if record_id(r.get('OWNER_ID')) == lead_id and
                (parse_time(r.get('CREATED_TIME')) is None or parse_time(r.get('CREATED_TIME')) <= as_of)]
        samples.append((lead, rows, result['pagination'][f'history_sample_{index}']))
    result['history'] = analyze_history(samples, options.target_statuses, population=len(leads),
                                        mode=options.history_mode, report_zone=period.start.tzinfo)
    result['data_quality']['history_current_status_mismatch'] = result['history']['current_status_mismatches']
    result['duplicate_signals']['multiple_deals_per_lead'] = result['lead_deal_links']['cohort_a']['leads_with_multiple_observed_deals']
    result['duplicate_signals']['repeated_target_entry_leads'] = result['history']['repeated_target_entry_leads']
    result['readiness'] = 'NOT_PROVEN: identifier presence and syntax do not prove valid offline attribution'
    if attribution:
        from .attribution import analyze_attribution
        result['attribution'] = analyze_attribution(leads, linked, deals, references, samples,
            lead_fields, deal_fields, period, attribution, legacy_mapping=options.source_mapping,
            yclid_fields=yclid_fields, links_complete=a_complete, link_control=link_control)
    result['requests'] = {'logical_queries': reader.queries, 'http_attempts': getattr(client, 'requests_made', None)}
    result['status'] = 'COMPLETE' if (
        all(value['status'] == 'AVAILABLE' for value in result['methods'].values())
        and all(value['status'] == 'AVAILABLE' and value['pagination_complete'] for value in result['pagination'].values())
        and not any(result['data_quality'].values()) and result['history']['complete_for_cohort']) else 'PARTIAL'
    return result


def project_statuses(rows):
    result = []
    for row in rows:
        technical = code(row.get('STATUS_ID'), 'UNSAFE_CODE')
        semantics = row.get('SEMANTICS')
        if semantics not in ('P', 'S', 'F'):
            extra = row.get('EXTRA')
            semantics = extra.get('SEMANTICS') if isinstance(extra, dict) else None
        result.append({'code': technical, 'name': safe_name(row.get('NAME'), technical),
                       'classification_from_crm': semantics if semantics in
                       ('P', 'S', 'F', 'process', 'success', 'failure', 'apology') else 'UNKNOWN',
                       'business_meaning': 'UNCONFIRMED'})
    return result


def scope_rows(rows, period, quality, label):
    quality[label + '_outside_period'] = sum(period.week_for(r.get('DATE_CREATE')) == 'OUTSIDE_PERIOD' for r in rows)
    quality[label + '_unknown_date'] = sum(parse_time(r.get('DATE_CREATE')) is None for r in rows)
    quality[label + '_invalid_record_id'] = sum(record_id(r.get('ID')) is None for r in rows)
    return [r for r in rows if record_id(r.get('ID')) and period.week_for(r.get('DATE_CREATE')) != 'OUTSIDE_PERIOD']


def unique_rows(rows):
    result, seen, duplicates = [], set(), 0
    for row in rows:
        key = record_id(row.get('ID'))
        if key in seen:
            duplicates += 1
        elif key:
            seen.add(key)
            result.append(row)
    return result, duplicates


def complete_stats(result, prefixes):
    return all(v['pagination_complete'] and not v['duplicate_ids'] for name, v in result['pagination'].items()
               if any(name == prefix or name.startswith(prefix) for prefix in prefixes))
