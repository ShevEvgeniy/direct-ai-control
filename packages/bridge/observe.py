"""ACC-006.3.2. One bounded observation. Never imports a delivery service or opens a ledger."""
import json
import os
import csv
import io
import re
import shutil
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from .config import Settings, outside_git, read_env
from .core import timestamp, valid_client_id
from .delivery import COUNTER, GOAL_ID, TARGET
from .dry_run import prepare_snapshot
from .metrika_source import FIELDS, SOURCE_FIELDS, MetrikaSource, VisitIndex
from .sources import BitrixSource
from .observer_direct import DirectCatalogue
from .products import ProductMapping, ProductMappingError, PRODUCT_FIELDS, observe_products, unknown_products
from .product_reports import product_files

MSK = timezone(timedelta(hours=3))
T0 = '2026-12-22T00:00:00+03:00'
ROOT = Path('C:/DirectAI_Data')


CHANNELS = ('DIRECT_SEARCH', 'DIRECT_NETWORK', 'DIRECT_RETARGETING', 'SEO_YANDEX',
            'SEO_GOOGLE', 'DIRECT_VISIT', 'REFERRAL', 'EMAIL', 'OTHER', 'UNKNOWN')


def channel(visit):
    evidence = visit.get('source_evidence', {})
    if visit.get('paid_origin') is True:
        if evidence.get('ym:s:lastDirectConditionType') == 'retargeting':
            return 'DIRECT_RETARGETING'
        return {'search': 'DIRECT_SEARCH', 'context': 'DIRECT_NETWORK'}.get(
            evidence.get('ym:s:lastDirectPlatformType'), 'UNKNOWN')
    traffic = evidence.get('ym:s:lastTrafficSource')
    if traffic == 'organic':
        return {'yandex': 'SEO_YANDEX', 'google': 'SEO_GOOGLE'}.get(
            evidence.get('ym:s:lastSearchEngineRoot'), 'OTHER')
    return {'direct': 'DIRECT_VISIT', 'referral': 'REFERRAL', 'email': 'EMAIL',
            'social': 'OTHER', 'messenger': 'OTHER', 'internal': 'OTHER',
            'recommend': 'OTHER', 'qrcode': 'OTHER', 'saved': 'OTHER',
            'ad': 'OTHER'}.get(traffic, 'UNKNOWN')


def inspect(event, diag, index, now, catalogue=None):
    try:
        created = timestamp(event['created'])
        first = timestamp(event['first'])
    except (KeyError, TypeError, ValueError, AttributeError):
        return 'HISTORY_REVIEW', None
    if not timestamp(T0) < created <= first < now:
        return 'TIME_REVIEW', None
    if not diag['business_candidate']:
        return 'BUSINESS_REVIEW', None
    if created.astimezone(MSK).date() >= now.astimezone(MSK).date():
        return 'WAIT_LOGS', None
    if not diag['current_time_filter_20d'] or not diag['level2']:
        return 'VISIT_REVIEW', None
    if event.get('paid_origin_proven') is not True:
        return 'OTHER_OR_UNCONFIRMED', None
    hits = [v for v in index.by_client.get(event['client_id'], ())
            if timestamp(v['time']) <= created]
    if len(hits) != 1 or hits[0]['counter'] != COUNTER or not hits[0].get('direct_campaign'):
        return 'CAMPAIGN_REVIEW', None
    if diag.get('recipient') != 'MIKIZOL':
        return 'RECIPIENT_REVIEW', None
    campaign = hits[0]['direct_campaign']
    if catalogue is None or not catalogue.confirmed(campaign):
        return 'CAMPAIGN_REVIEW', campaign
    return 'DIRECT_REVIEW', campaign


def observe(settings, now, crm, source, catalogue=None, product_mapping=None):
    if (settings.main_counter, settings.control_counter, settings.target) != (
            COUNTER, '96671860', 'mikizol_qualified_lead'):
        raise ValueError('scope')
    start = timestamp(T0)
    if now <= start:
        return dict(status='WAIT_T0')
    # Rebuild the entire eligible cohort on every run, including overnight/weekend changes.
    lower = max(start, now - timedelta(days=20))
    crm.qualification_enabled = True
    snap = crm.snapshot(lower, now)
    if not snap.complete or not snap.coverage.get('links_complete'):
        raise ValueError('partial')
    report = dict(status='OBSERVED', since=lower.isoformat(), leads=snap.coverage['investigated'],
                  mik=snap.coverage['confirmed_mik'], cases=[], first_review=None,
                  scan='FULL_ELIGIBLE_COHORT_NO_48H_CHECKPOINT',
                  channel_counts={key: 0 for key in CHANNELS},
                  product_mapping=dict(status='NO_MIK_CASES' if product_mapping else 'NOT_CONFIGURED',
                                       version=product_mapping.version if product_mapping else 'UNAVAILABLE'))
    if not report['mik']:
        return report
    product_records, report['product_mapping'] = observe_products(snap, crm, product_mapping)
    through = now.astimezone(MSK).date() - timedelta(days=1)
    try:
        source.validate()
        source.fields = FIELDS + SOURCE_FIELDS
        index = source.visits((through - timedelta(days=20)).isoformat(), through.isoformat())
    except Exception as exc:
        report.update(status='INCOMPLETE_LOGS', error_type=type(exc).__name__)
        index = VisitIndex(settings)
        index.complete = True  # Empty evidence, never positive matching evidence.
    report['logs_through'] = through.isoformat()
    events, excluded, rows = prepare_snapshot(snap, crm, index, settings, now,
                                               reviewed={}, changed=True)
    report['excluded'] = excluded
    if len(events) != len(rows):
        raise ValueError('incomplete')
    for event, row in zip(events, rows):
        state, campaign = inspect(event, row, index, now, catalogue)
        if report['status'] == 'INCOMPLETE_LOGS' and state in (
                'VISIT_REVIEW', 'WAIT_LOGS', 'OTHER_OR_UNCONFIRMED', 'CAMPAIGN_REVIEW'):
            state = 'WAIT_LOGS'
        hits = [v for v in index.by_client.get(event.get('client_id'), ())
                if timestamp(v['time']) <= timestamp(event['created'])]
        attribution = channel(hits[0]) if len(hits) == 1 and hits[0]['counter'] == COUNTER else 'UNKNOWN'
        report['channel_counts'][attribution] += 1
        campaign = campaign or (hits[0].get('direct_campaign') if len(hits) == 1 else None)
        item = catalogue.campaigns.get(str(campaign), {}) if catalogue is not None else {}
        rules = {key: 'TRUE' if event.get(key) is True else 'FALSE' if event.get(key) is False
                 else 'UNKNOWN' for key in ('manager_confirmed', 'commercial', 'unique_request')}
        # The ownership decision never promotes observed exclusivity or history.
        rules.update(sender_exclusive='UNKNOWN', never_sent='UNKNOWN')
        report['cases'].append(dict(ref=row['case_ref'], created=event.get('created'),
            qualified=event.get('first'), state=state, campaign=campaign,
            campaign_type=item.get('type', 'UNKNOWN'),
            campaign_confirmed=bool(catalogue and catalogue.confirmed(campaign)),
            channel=attribution, plausible_visits=len(hits), relationship=row.get('relationship', 'UNKNOWN'),
            commercial_need=rules['commercial'], deal_link='CONFIRMED' if event.get('commercial') is True else 'UNPROVEN',
            client_id_status='VALID' if valid_client_id(event.get('client_id')) else 'INVALID_OR_MISSING',
            business_rules=rules, reasons=list(dict.fromkeys(row['reasons']+[state])),
            ready_to_send=False, readiness='MANUAL_REVIEW_ONLY' if state == 'DIRECT_REVIEW' else 'HOLD'))
        report['cases'][-1].update(product_records.get(event['request_key'],
            unknown_products(report['product_mapping']['version'], report['product_mapping']['status'])))
        if state == 'DIRECT_REVIEW' and report['first_review'] is None:
            report['first_review'] = row['case_ref']
    return report


def save(directory, now, report):
    directory.mkdir(parents=True, exist_ok=True)
    run_id = uuid4().hex
    data = dict(report, run_id=run_id, checked=now.astimezone(MSK).isoformat(), t0=T0,
                counter=COUNTER, goal=GOAL_ID, target=TARGET, upload_enabled=False,
                dry_run=True, sender_exclusive='UNKNOWN', never_sent='UNKNOWN', sent=0)
    cases = [dict(unknown_products(), **case) for case in data.get('cases', [])]
    data['cases'] = cases
    raw = json.dumps(data, ensure_ascii=False, indent=2)
    if len(raw.encode('utf-8')) > 4*1024*1024:
        raise ValueError('REPORT_BYTES_BUDGET')
    columns = ('ref', 'created', 'qualified', 'channel', 'campaign', 'campaign_type',
               'plausible_visits', 'relationship', 'commercial_need', 'deal_link',
               'client_id_status', 'state', 'readiness', 'reasons', 'business_rules') + PRODUCT_FIELDS
    stream = io.StringIO(newline='')
    writer = csv.DictWriter(stream, fieldnames=('run_id',)+columns)
    writer.writeheader()
    for row in cases:
        writer.writerow(dict(run_id=run_id, **{k: json.dumps(row[k], ensure_ascii=False)
            if isinstance(row.get(k), (dict, list)) else row.get(k) for k in columns}))
    lines = ['# Наблюдение ACC-006.3.2', '', 'Статус: '+data['status'],
             'Проверено: '+data['checked'], 'Run: '+run_id, '',
             'DRY_RUN=true; UPLOAD_ENABLED=false; отправлено: 0.',
             'sender_exclusive=UNKNOWN; never_sent=UNKNOWN.', '',
             'Каналы: '+json.dumps(data.get('channel_counts', {}), ensure_ascii=False),
             'Товарная классификация: '+json.dumps(data.get('product_mapping', {}), ensure_ascii=False), '']
    if not cases:
        lines += ['Квалифицированных кандидатов в текущем снимке нет. Ожидание следующего запуска.', '']
    for row in cases:
        lines += ['## '+row['ref'], '']
        for key in columns[1:]:
            lines.append('- '+key+': '+str(row.get(key, 'UNKNOWN')))
        lines.append('')
    # Publish JSON last; all three artifacts carry the same generation ID.
    outputs = [(directory/(run_id+'.json'), raw),
               (directory/'latest-report.md', '\n'.join(lines)),
               (directory/'candidate-summary.csv', stream.getvalue())]
    outputs += [(directory/name, content) for name, content in product_files(cases,
        run_id=run_id, checked=data['checked'], status=data['status'],
        mapping_version=(data.get('product_mapping') or {}).get('version')).items()]
    outputs.append((directory/'latest.json', raw))
    for path, content in outputs:
        tmp = directory/(run_id+'-'+path.name+'.tmp')
        with tmp.open('w', encoding='utf-8', newline='') as stream:
            stream.write(content)
        tmp.replace(path)
    # Bounded local snapshot retention; never touch installation reports/subdirs.
    snapshots = sorted((p for p in directory.glob('*.json') if re.fullmatch('[a-f0-9]{32}.json', p.name)),
                       key=lambda p: p.stat().st_mtime, reverse=True)
    for path in snapshots[120:]:
        path.unlink()
    return data


@contextmanager
def run_lock(directory):
    import msvcrt
    directory.mkdir(parents=True, exist_ok=True)
    with (directory/'.observer.lock').open('a+b') as stream:
        if stream.tell() == 0:
            stream.write(b'0')
            stream.flush()
        stream.seek(0)
        try:
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            yield False
            return
        try:
            yield True
        finally:
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)


def main():
    now = datetime.now(timezone.utc)
    if os.name != 'nt':
        return 2
    try:
        directory = outside_git(ROOT / 'reports/ACC-006.3.2')
        with run_lock(directory) as acquired:
            if not acquired:
                return 0
            begun = time.monotonic()
            crm = source = catalogue = None
            save(directory, now, dict(status='RUNNING'))
            try:
                settings = Settings.load(ROOT / 'config/bridge.env')
                product_mapping = None
                mapping_error = None
                try:
                    product_mapping = ProductMapping.load(ROOT / 'config/product_mapping.json')
                except ProductMappingError as exc:
                    mapping_error = str(exc)
                if now <= timestamp(T0):
                    report = observe(settings, now, None, None)
                else:
                    if shutil.disk_usage(directory).free < 1024*1024*1024:
                        raise ValueError('LOW_DISK_SPACE')
                    env = read_env(Path('C:/CJM_Workbench/.env'))
                    env.update(read_env(ROOT / 'config/.env'))
                    env.update(os.environ)
                    catalogue = DirectCatalogue(env.get('YANDEX_DIRECT_TOKEN'),
                        read_only=env.get('YANDEX_DIRECT_READ_ONLY', '').lower() == 'true').load()
                    crm = BitrixSource(settings)
                    source = MetrikaSource(settings, env.get('YANDEX_METRICA_TOKEN'))
                    source.validate()
                    report = observe(settings, now, crm, source, catalogue, product_mapping)
                if mapping_error:
                    report['product_mapping_load_error'] = mapping_error
            except Exception as exc:
                code = str(exc)
                report = dict(status='FAILED', error_type=type(exc).__name__,
                              error_code=code if re.fullmatch('[A-Z][A-Z0-9_]{1,80}', code) else 'REDACTED')
            report['resources'] = dict(duration_seconds=round(time.monotonic()-begun, 3),
                crm_requests=getattr(getattr(crm, 'client', None), 'requests_made', 0),
                crm_bytes=getattr(getattr(crm, 'client', None), 'bytes_received', 0),
                metrika_requests=getattr(source, 'attempts', 0),
                logs_bytes=getattr(source, 'bytes_downloaded', 0),
                logs_exports=getattr(source, 'exports', []),
                direct_requests=getattr(catalogue, 'calls', 0),
                direct_bytes=getattr(catalogue, 'bytes_received', 0),
                disk_free_bytes=shutil.disk_usage(directory).free)
            report['direct_account'] = 'mymikizol'
            report['direct_catalogue_complete'] = bool(catalogue and catalogue.complete)
            report['direct_campaigns'] = len(catalogue.campaigns) if catalogue is not None else 0
            save(directory, now, report)
            return 0 if report['status'] in ('OBSERVED', 'WAIT_T0') else 1
    except Exception:
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
