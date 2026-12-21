"""One foreground real-data DRY_RUN. No scheduler, upload client or background process."""
import argparse
import hashlib
import hmac
import json
import secrets
import sqlite3
import sys
import tempfile
import uuid
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from .config import Settings, outside_git, read_env
from .core import (BUSINESS_RULES, BridgeError, event_reasons, run, timestamp,
                   valid_client_id, validate_journal)
from .metrika_source import MetrikaSource
from .scoped import prepare
from .sources import BitrixSource, unknown_review


def journal_summary(path):
    path = Path(path)
    if not path.exists():
        return {'events': 0, 'decisions': 0, 'runs': 0, 'states': {}, 'checkpoint': None, 'sent': 0}
    try:
        con = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)
        try:
            if con.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
                raise BridgeError('JOURNAL_INTEGRITY_FAILED')
            tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if 'dry_meta' not in tables:
                raise BridgeError('FOREIGN_JOURNAL')
            checkpoint = con.execute('SELECT upper FROM dry_checkpoint WHERE id=1').fetchone()
            return {'events': con.execute('SELECT count(*) FROM dry_events').fetchone()[0],
                    'decisions': con.execute('SELECT count(*) FROM dry_decisions').fetchone()[0],
                    'runs': con.execute('SELECT count(*) FROM dry_runs').fetchone()[0],
                    'states': dict(con.execute('SELECT state,count(*) FROM dry_events GROUP BY state')),
                    'checkpoint': checkpoint[0] if checkpoint else None,
                    'sent': con.execute('SELECT coalesce(sum(sent),0) FROM dry_runs').fetchone()[0]}
        finally:
            con.close()
    except sqlite3.Error:
        raise BridgeError('JOURNAL_UNAVAILABLE') from None


def prepare_snapshot(snapshot, crm, visits, settings, now, *, changed=False, reviewed=None):
    histories, matches = {}, {}
    def review(lead, history):
        result = unknown_review(lead, history)
        histories[result['request_key']] = history
        return result
    def visits_for(lead, history):
        result = visits.matches(lead, history)
        matches['lead:' + str(lead['ID'])] = result
        return result
    events, excluded = prepare(snapshot.source, crm.history_reader, review, visits_for,
                               complete=snapshot.complete and visits.complete,
                               now=now, include_changed=changed)
    if reviewed is not None:
        from .qualification import qualify
        for event in events:
            plausible = matches.get(event['request_key'], [])
            event['paid_origin_proven'] = (len(plausible) == 1
                and plausible[0]['counter'] == settings.main_counter
                and plausible[0].get('paid_origin') is True)
        qualify(events, snapshot.links, settings, reviewed, now,
                links_complete=snapshot.coverage.get('links_complete') is True,
                lead_facts={'lead:' + str(lead['ID']): lead for lead, _ in snapshot.source})
    diagnostics = []
    lower = snapshot.lower
    for event in events:
        request = event['request_key']
        alias = 'CASE-' + hmac.new(settings.secret, request.encode(), hashlib.sha256).hexdigest()[:16]
        plausible = matches.get(request, [])
        main = [v for v in plausible if v['counter'] == settings.main_counter]
        control = [v for v in plausible if v['counter'] == settings.control_counter]
        l1 = (event.get('history_complete') is True and event.get('status') == 'CONVERTED'
              and type(event.get('entries')) is int and event.get('entries') == 1
              and event.get('no_reversal') is True and valid_client_id(event.get('client_id')))
        # Strict pilot policy: retain multiple plausible visits rather than silently picking one.
        l2 = bool(l1 and len(plausible) == 1 and len(main) == 1 and not control)
        reasons = event_reasons(event, settings.main_counter, lower, now, settings.max_visit_age_days)
        first = histories[request].get('first_confirmed')
        temporal = (l2 and timestamp(event['visit']) <= timestamp(event['created']) <= first < now
                    and now - timestamp(event['visit']) < timedelta(days=settings.max_visit_age_days))
        technical_then = (l1 and first is not None and any(
            timedelta(0) <= first - timestamp(v['time']) < timedelta(days=settings.max_visit_age_days)
            for v in main))
        compatible_all = visits.by_client.get(event.get('client_id'), ())
        previous_21 = bool(l1 and main and any(
            timestamp(v['time']) <= now and now - timestamp(v['time']) <= timedelta(days=21)
            for v in compatible_all))
        diagnostics.append({'case_ref': alias, 'level1': l1, 'level2': l2,
                            'level3': not reasons, 'main_counter_preceding_match': bool(main),
                            'control_counter_preceding_match': bool(control),
                            'plausible_visits': len(plausible),
                            'counter_clientid_anytime_match': visits.exact_match(event.get('client_id')),
                            'current_time_filter_20d': bool(temporal),
                            'historical_technical_time_at_qualification': bool(technical_then),
                            'previous_control_21d_screen': previous_21,
                            'first_confirmation': first.isoformat() if first else None,
                            'qualification_in_window': bool(first and snapshot.lower <= first < snapshot.upper),
                            'created_before_window': timestamp(event['created']) < snapshot.lower,
                            'primary_decision': reasons[0] if reasons else 'READY', 'reasons': reasons,
                            'unknown_business_rules': [k for k in BUSINESS_RULES if event.get(k) is None],
                            'business_evidence': event.get('business_evidence', {})})
        if reviewed is not None:
            diagnostics[-1].update(event['qualification'],
                                   **{name: event.get(name) for name in BUSINESS_RULES},
                                   business_candidate=not event.get('transfer_unverified') and all(event[k] is True for k in BUSINESS_RULES[:3]))
    return events, excluded, diagnostics


def replay(events, path, settings, lower, now, *, namespace, checkpoint=False):
    before = journal_summary(path)
    options = dict(secret=settings.secret, portal=settings.portal, counter=settings.main_counter,
                   start=lower.isoformat(), now=now, namespace=namespace,
                   max_visit_age_days=settings.max_visit_age_days)
    if checkpoint:
        options['checkpoint_upper'] = now.isoformat()
    first = run(events, path, **options)
    middle = journal_summary(path)
    second = run(events, path, **options)
    after = journal_summary(path)
    if after['events'] != middle['events'] or second['counts'].get('SIMULATED', 0):
        raise BridgeError('REPLAY_CREATED_NEW_RESERVATION')
    if first['sent'] or second['sent'] or after['sent']:
        raise BridgeError('DRY_RUN_INVARIANT_FAILED')
    return {'first': first, 'second': second, 'before': before, 'after': after,
            'first_new_reservations': middle['events'] - before['events'],
            'second_new_reservations': after['events'] - middle['events']}


def mock_replay(now):
    row = dict(business='MIKIZOL', confidence='CONFIRMED', request_key='synthetic-request',
               history_complete=True, status='CONVERTED', entries=1, no_reversal=True,
               client_id='1234567890123456789', visit_client_id='1234567890123456789',
               counter='123', unambiguous_visit=True,
               visit=(now-timedelta(hours=3)).isoformat(),
               created=(now-timedelta(hours=2)).isoformat(), first=(now-timedelta(hours=1)).isoformat(),
               **{k: True for k in BUSINESS_RULES})
    with tempfile.TemporaryDirectory(prefix='acc005-mock-') as directory:
        secret = secrets.token_bytes(32)
        db = Path(directory) / 'mock.sqlite'
        options = dict(secret=secret, portal='synthetic.invalid', counter='123',
                       start=(now-timedelta(days=1)).isoformat(), now=now, namespace='MOCK')
        first, second = run([row], db, **options), run([row], db, **options)
        assert first['counts'] == {'SIMULATED': 1}
        assert second['counts'] == {'ALREADY_SIMULATED': 1}
    return {'first_simulated': 1, 'second_new_reservations': 0,
            'second_already_simulated': 1, 'namespace': 'MOCK', 'sent': 0}


def inspect_local_exports(root):
    """Read local schemas/metadata only; never read visitor values for discovery."""
    import csv
    examined, matching_schema, proven = 0, 0, 0
    required = {'ym:s:visitID', 'ym:s:clientID', 'ym:s:dateTime'}
    data = Path(root) / 'data'
    if not data.exists():
        return {'files_examined': 0, 'matching_schema': 0, 'proven_full_period': 0}
    for path in data.rglob('*'):
        if path.suffix not in ('.csv', '.tsv', '.parquet') or not path.is_file():
            continue
        examined += 1
        try:
            if path.suffix == '.parquet':
                import pyarrow.parquet as parquet
                fields = set(parquet.ParquetFile(path).schema.names)
            else:
                with path.open(encoding='utf-8-sig') as stream:
                    fields = set(next(csv.reader(stream, delimiter='\t' if path.suffix == '.tsv' else ',')))
            matching_schema += required <= fields
        except (OSError, ValueError, ImportError, StopIteration):
            continue
    # No normalized legacy snapshot is trusted without counter/date/part provenance.
    return {'files_examined': examined, 'matching_schema': matching_schema,
            'proven_full_period': proven, 'policy': 'REUSE_PROVEN_SERVER_EXPORT_WHEN_LOCAL_PROVENANCE_MISSING'}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, default=Path('C:/DirectAI_Data/config/bridge.env'))
    parser.add_argument('--directory', type=Path, default=Path('C:/DirectAI_Data/bridge/dry_run'))
    parser.add_argument('--reports', type=Path, default=Path('C:/DirectAI_Data/reports/ACC-005.1'))
    parser.add_argument('--cjm-root', type=Path, default=Path('C:/CJM_Workbench'))
    parser.add_argument('--date-from', required=True)
    parser.add_argument('--date-to', required=True)
    parser.add_argument('--visits-from', required=True)
    parser.add_argument('--test-results', type=Path)
    parser.add_argument('--acc005-3', action='store_true', dest='pilot')
    parser.add_argument('--review-file', type=Path)
    args = parser.parse_args(argv)
    if args.review_file and not args.pilot:
        parser.error('--review-file requires --acc005-3')
    output = None
    try:
        from packages.connectors.bitrix24.quality_period import Period
        from .reports import write_reports
        now = datetime.now(timezone.utc)
        settings = Settings.load(args.config)
        from .qualification import reviews, summary
        reviewed = reviews(args.review_file) if args.pilot else None
        directory = outside_git(args.directory)
        if args.pilot:
            directory = outside_git(directory / 'ACC-005.3' / str(uuid.uuid4()))
        output = outside_git(args.reports) / str(uuid.uuid4())
        output.mkdir(parents=True, exist_ok=False)
        directory.mkdir(parents=True, exist_ok=True)
        historical_dir = directory / 'historical' / output.name
        historical_dir.mkdir(parents=True, exist_ok=False)
        live_path = directory / 'acc005-dry.sqlite'
        validate_journal(live_path, settings.secret, settings.portal,
                         settings.main_counter, 'LIVE_DRY_RUN')
        test_results = (json.loads(outside_git(args.test_results).read_text(encoding='utf-8'))
                        if args.test_results else {'status': 'NOT_PROVIDED'})
        period = Period.build(args.date_from, args.date_to, settings.timezone)
        values = read_env(args.cjm_root / '.env')
        values.update(read_env(Path('C:/DirectAI_Data/config/.env')))
        import os
        values.update(os.environ)
        local_exports = inspect_local_exports(args.cjm_root)
        metrika = MetrikaSource(settings, values.get('YANDEX_METRICA_TOKEN'), cjm_root=args.cjm_root)
        if args.pilot:
            from .metrika_source import FIELDS
            metrika.fields = FIELDS + ('ym:s:lastAdvEngine', 'ym:s:lastDirectClickOrder')
        counters = metrika.validate()
        yesterday = (now.astimezone(ZoneInfo(settings.timezone))-timedelta(days=1)).date().isoformat()
        visits = metrika.visits(args.visits_from, yesterday)
        crm = BitrixSource(settings)
        crm.qualification_enabled = args.pilot
        historical = crm.snapshot(period.start, period.end)
        previous = journal_summary(live_path)['checkpoint']
        upper = now
        lower = (upper - timedelta(hours=48) if args.pilot else
                 (timestamp(previous) if previous else upper) - timedelta(hours=settings.lookback_hours))
        if lower >= upper:
            raise BridgeError('INVALID_CHECKPOINT')
        live = crm.snapshot(lower, upper, modified=True)
        h_events, h_excluded, h_diag = prepare_snapshot(historical, crm, visits, settings, now, reviewed=reviewed)
        l_events, l_excluded, l_diag = prepare_snapshot(live, crm, visits, settings, now, changed=True, reviewed=reviewed)
        pair_audit = None
        if args.pilot:
            from .qualification_pairs import audit_pairs
            pair_audit = audit_pairs(historical, crm, settings, h_diag)
        h_replay = replay(h_events, historical_dir / 'acc005-history.sqlite', settings, period.start,
                          now, namespace='HISTORICAL')
        l_replay = replay(l_events, live_path, settings, lower, now,
                          namespace='LIVE_DRY_RUN', checkpoint=True)
        evidence = {'run_id': output.name, 'now': now.isoformat(), 'settings': settings.summary(),
                    'historical_source': historical.coverage, 'live_source': live.coverage,
                    'historical_excluded': h_excluded, 'live_excluded': l_excluded,
                    'historical': h_diag, 'live': l_diag, 'historical_replay': h_replay,
                    'live_replay': l_replay, 'mock': mock_replay(now),
                    'test_results': test_results, 'counters': counters, 'local_exports': local_exports,
                    'visits_coverage': visits.coverage, 'metrika_exports': metrika.exports,
                    'http': {'bitrix': crm.attempts(), 'metrika': metrika.attempts,
                             'direct': 0, 'roistat': 0},
                    'today_visits_available': False, 'scheduler_installed': False}
        evidence['pilot'] = args.pilot
        write_reports(output, evidence)
        if args.pilot:
            refs = {r['ref'] for r in h_diag + l_diag if r['ref']}
            pilot = dict(historical=summary(h_diag), modified=summary(l_diag),
                         unused_reviews=len(set(reviewed) - refs), upload_enabled=False,
                         roistat_live=False, sent=0, pair_audit=pair_audit,
                         modified_window_hours=48,
                         journals_isolated=True,
                         source_scopes_can_overlap=True,
                         overlapping_event_keys=len({r['case_ref'] for r in h_diag}
                                                    & {r['case_ref'] for r in l_diag}))
            (output / '15-qualification.json').write_text(json.dumps(pilot, indent=2), encoding='utf-8')
        # Exact identifier checks against all retained visitor identities, without printing any.
        text = '\n'.join(path.read_text(encoding='utf-8-sig') for path in output.iterdir())
        import re
        tokens = set(re.findall(r'(?<![0-9])[0-9]{8,}(?![0-9])', text))
        identifiers = set(visits.by_client) | {key[1] for key in visits.identities}
        if identifiers & tokens or settings.secret.hex() in text:
            raise BridgeError('REPORT_PRIVACY_CHECK_FAILED')
        for path in (live_path, historical_dir / 'acc005-history.sqlite'):
            body = path.read_bytes()
            if settings.secret.hex().encode() in body or any(
                    str(e['client_id']).encode() in body for e in h_events+l_events
                    if valid_client_id(e.get('client_id'))):
                raise BridgeError('JOURNAL_PRIVACY_CHECK_FAILED')
        print(json.dumps({'status': 'DRY_RUN_COMPLETE', 'run_id': output.name,
                          'historical': {k: sum(bool(r[k]) for r in h_diag)
                                         for k in ('level1', 'level2', 'level3')},
                          'live': {k: sum(bool(r[k]) for r in l_diag)
                                   for k in ('level1', 'level2', 'level3')},
                          'new_reservations_on_replay': l_replay['second_new_reservations'],
                          'sent': 0, 'http': evidence['http']}))
        return 0
    except Exception as error:
        code = str(error) if isinstance(error, BridgeError) else 'UNEXPECTED_LOCAL_ERROR'
        if output is not None:
            (output / 'failure.json').write_text(json.dumps({'status': 'FAILED', 'code': code}),
                                                 encoding='utf-8')
        print('ACC005_DRY_RUN_FAILED: ' + code, file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
