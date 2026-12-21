"""ACC-006.3.2. One bounded observation. Never imports a delivery service or opens a ledger."""
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from .config import Settings, outside_git, read_env
from .core import timestamp
from .delivery import COUNTER, GOAL_ID, TARGET
from .dry_run import prepare_snapshot
from .metrika_source import FIELDS, MetrikaSource
from .sources import BitrixSource

MSK = timezone(timedelta(hours=3))
T0 = '2026-12-22T00:00:00+03:00'
ROOT = Path('C:/DirectAI_Data')


def inspect(event, diag, index, now):
    created = timestamp(event['created'])
    try:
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
    return 'DIRECT_REVIEW', hits[0]['direct_campaign']


def observe(settings, now, crm, source):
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
                  mik=snap.coverage['confirmed_mik'], cases=[], first_review=None)
    if not report['mik']:
        return report
    through = now.astimezone(MSK).date() - timedelta(days=1)
    try:
        source.validate()
        source.fields = FIELDS + ('ym:s:lastAdvEngine', 'ym:s:lastDirectClickOrder')
        index = source.visits((through - timedelta(days=20)).isoformat(), through.isoformat())
    except Exception as exc:
        return dict(report, status='INCOMPLETE_LOGS', error_type=type(exc).__name__)
    report['logs_through'] = through.isoformat()
    events, excluded, rows = prepare_snapshot(snap, crm, index, settings, now, reviewed={})
    report['excluded'] = excluded
    if len(events) != len(rows):
        raise ValueError('incomplete')
    for event, row in zip(events, rows):
        state, campaign = inspect(event, row, index, now)
        report['cases'].append(dict(ref=row['case_ref'], state=state, campaign=campaign,
                                    reasons=row['reasons']))
        if state == 'DIRECT_REVIEW' and report['first_review'] is None:
            report['first_review'] = row['case_ref']
    return report


def save(directory, now, report):
    directory.mkdir(parents=True, exist_ok=True)
    run_id = uuid4().hex
    data = dict(report, run_id=run_id, checked=now.astimezone(MSK).isoformat(), t0=T0,
                counter=COUNTER, goal=GOAL_ID, target=TARGET, upload_enabled=False,
                sender_exclusive='UNKNOWN', never_sent='UNKNOWN', sent=0)
    raw = json.dumps(data, indent=2)
    (directory / (run_id + '.json')).write_text(raw, encoding='utf-8')
    tmp = directory / (run_id + '.tmp')
    tmp.write_text(raw, encoding='utf-8')
    tmp.replace(directory / 'latest.json')


def main():
    now = datetime.now(timezone.utc)
    if os.name != 'nt':
        return 2
    try:
        directory = outside_git(ROOT / 'reports/ACC-006.3.2')
        try:
            settings = Settings.load(ROOT / 'config/bridge.env')
            env = read_env(Path('C:/CJM_Workbench/.env'))
            env.update(read_env(ROOT / 'config/.env'))
            env.update(os.environ)
            report = observe(settings, now, BitrixSource(settings),
                             MetrikaSource(settings, env.get('YANDEX_METRICA_TOKEN')))
        except Exception as exc:
            save(directory, now, dict(status='FAILED', error_type=type(exc).__name__))
            return 1
        save(directory, now, report)
        return 0 if report['status'] in ('OBSERVED', 'WAIT_T0') else 1
    except Exception:
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
