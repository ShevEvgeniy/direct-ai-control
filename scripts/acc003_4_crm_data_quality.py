"""Plan by default. Network is possible only with explicit --execute."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from packages.connectors.bitrix24.config import ROOT, ConfigError, load_config
from packages.connectors.bitrix24.quality import QualityOptions, collect_quality, estimate_requests
from packages.connectors.bitrix24.quality_period import Period
from packages.connectors.bitrix24.quality_reports import save_quality
from packages.connectors.bitrix24.attribution_classification import AttributionOptions, load_mapping


def parser():
    result = argparse.ArgumentParser(description='ACC-003.4: read-only CRM data quality; default is plan only')
    result.add_argument('--date-from')
    result.add_argument('--date-to')
    result.add_argument('--timezone', default='Europe/Moscow')
    result.add_argument('--max-records', type=int, default=100, help='default limit for leads and each deal cohort')
    result.add_argument('--max-leads', type=int)
    result.add_argument('--max-deals', type=int)
    result.add_argument('--max-dictionary-records', type=int, default=5000)
    result.add_argument('--max-history-records', type=int, default=500)
    result.add_argument('--history-leads', type=int, default=10)
    result.add_argument('--history-mode', choices=('off', 'sample', 'full'), default='sample')
    result.add_argument('--target-status', action='append', default=[])
    result.add_argument('--yclid-field', action='append', default=[])
    result.add_argument('--source-mapping', type=Path, help='local JSON object: technical source code -> channel')
    result.add_argument('--max-requests', type=int, default=500, help='hard HTTP attempt budget including retries')
    result.add_argument('--max-pages', type=int, default=200)
    result.add_argument('--min-interval', type=float, default=0.5)
    result.add_argument('--estimate-leads', type=int, default=300)
    result.add_argument('--estimate-deals', type=int, default=800)
    result.add_argument('--estimate-categories', type=int, default=2)
    result.add_argument('--estimate-dictionary-rows', type=int, default=50)
    result.add_argument('--attribution-quality', action='store_true')
    result.add_argument('--comparison-date')
    result.add_argument('--business-mapping', type=Path)
    result.add_argument('--status-mapping', type=Path)
    result.add_argument('--link-control-limit', type=int, default=0)
    result.add_argument('--diagnostic-field', action='append', default=[])
    mode = result.add_mutually_exclusive_group()
    mode.add_argument('--plan', action='store_true')
    mode.add_argument('--execute', action='store_true')
    return result


def main(argv=None, *, root=ROOT):
    args = parser().parse_args(argv)
    try:
        period = Period.build(args.date_from, args.date_to, args.timezone)
        mapping = json.loads(args.source_mapping.read_text(encoding='utf-8-sig')) if args.source_mapping else {}
        if not isinstance(mapping, dict):
            raise ConfigError('INVALID_SOURCE_MAPPING')
        options = QualityOptions(lead_limit=args.max_leads if args.max_leads is not None else args.max_records,
            deal_limit=args.max_deals if args.max_deals is not None else args.max_records,
            dictionary_limit=args.max_dictionary_records, history_record_limit=args.max_history_records,
            history_leads=args.history_leads, history_mode=args.history_mode,
            max_requests=args.max_requests, max_pages=args.max_pages, min_interval=args.min_interval,
            target_statuses=tuple(args.target_status), source_mapping=mapping, yclid_fields=tuple(args.yclid_field))
        attribution = AttributionOptions(business_mapping=load_mapping(args.business_mapping),
            status_mapping=load_mapping(args.status_mapping), comparison_date=args.comparison_date,
            link_control_limit=args.link_control_limit, diagnostic_fields=tuple(args.diagnostic_field)) if (
                args.attribution_quality or args.comparison_date or args.business_mapping or args.status_mapping or
                args.link_control_limit or args.diagnostic_field) else None
        if attribution and attribution.comparison_date:
            from datetime import date
            if not period.start.date() < date.fromisoformat(attribution.comparison_date) < period.end.date():
                raise ConfigError('INVALID_COMPARISON_DATE')
        estimate = estimate_requests(args.estimate_leads, args.estimate_deals, options,
                                    categories=args.estimate_categories, dictionary_rows=args.estimate_dictionary_rows)
        if attribution:
            estimate['link_control_extra_queries_up_to'] = attribution.link_control_limit + 1 if attribution.link_control_limit else 0
        print(json.dumps({'mode': 'EXECUTE' if args.execute else 'PLAN_ONLY',
                          'period': period.as_dict(),
                          'limits': {'leads': options.lead_limit, 'deals_per_cohort': options.deal_limit,
                                     'dictionary_per_type': options.dictionary_limit,
                                     'history_per_lead': options.history_record_limit},
                          'request_estimate': estimate,
                          'attribution': attribution.public_settings() if attribution else None}, ensure_ascii=True), flush=True)
        if not args.execute:
            return 0
        config = load_config(Path(root) / 'config/.env')
        if not config.webhook or not config.enabled:
            print('WAITING_FOR_CREDENTIALS' if not config.webhook else 'DISABLED')
            return 2
        result = collect_quality(config, period, options, **({'attribution': attribution} if attribution else {}))
        save_quality(result, root)
        print(json.dumps({'run_id': result['run_id'], 'status': result['status']}, ensure_ascii=True))
        return 0 if result['status'] == 'COMPLETE' else 2
    except ConfigError as exc:
        # All ConfigError codes are local constants; never echo configuration values.
        safe = str(exc)
        print(safe if safe in {'INVALID_QUALITY_LIMIT', 'INVALID_HISTORY_MODE_OR_INTERVAL',
            'INVALID_SOURCE_MAPPING', 'INVALID_FIELD_OR_STATUS_CODE', 'INVALID_PERIOD_OR_TIMEZONE',
            'INVALID_ESTIMATE', 'PERIOD_NOT_FINISHED', 'NAIVE_DIAGNOSTIC_TIME', 'READ_ONLY_REQUIRED',
            'INVALID_CONFIG', 'INVALID_WEBHOOK', 'INVALID_BOOLEAN', 'INVALID_LIMIT', 'INVALID_ATTRIBUTION_MAPPING',
            'INVALID_LINK_CONTROL_LIMIT', 'INVALID_COMPARISON_DATE', 'UNSAFE_DIAGNOSTIC_FIELD',
            'RESPONSIBLE_IS_ADDITIONAL_ONLY', 'INSUFFICIENT_ATTRIBUTION_EVIDENCE', 'INVALID_STATUS_MAPPING',
            'INVALID_COUNTER_HINT', 'INVALID_MAPPING_FILE', 'INVALID_ID_BATCH'} else 'INVALID_CONFIG')
        return 1
    except Exception:
        print('QUALITY_DIAGNOSTICS_FAILED: details suppressed')
        return 1


if __name__ == '__main__':
    sys.exit(main())
