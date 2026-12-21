"""Offline rehearsal and HMAC journal. There is deliberately no HTTP transport."""
import csv
import hashlib
import hmac
import io
import json
import re
import sqlite3
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

TARGET = 'mikizol_qualified_lead'
VERSION = '005.1.1'
BUSINESS_RULES = ('manager_confirmed', 'commercial', 'unique_request',
                  'sender_exclusive', 'never_sent')


class BridgeError(ValueError):
    """A fixed, non-sensitive error code, without remote responses or DB paths."""


def timestamp(value):
    if not isinstance(value, str):
        raise ValueError('invalid time')
    dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if dt.utcoffset() is None:
        raise ValueError('timezone required')
    return dt.astimezone(timezone.utc)


def unix_seconds(value):
    seconds = (timestamp(value) - datetime(1970, 1, 1, tzinfo=timezone.utc)) // timedelta(seconds=1)
    if seconds < 0:
        raise ValueError('invalid epoch')
    return seconds


def valid_client_id(value):
    return (isinstance(value, str) and bool(re.fullmatch(r'[1-9][0-9]{7,19}', value))
            and int(value) <= 18446744073709551615)


def event_reasons(e, counter, start, now, max_visit_age_days=20):
    """Report every failed gate; UNKNOWN is never promoted to positive evidence."""
    if e.get('business') != 'MIKIZOL' or e.get('confidence') != 'CONFIRMED':
        return ['OUT_OF_SCOPE']
    reasons = []
    if e.get('transfer_unverified'):
        reasons.append('TRANSFER_ORIGIN_UNPROVEN')
    if e.get('history_complete') is not True:
        reasons.append('INCOMPLETE_HISTORY')
    if (e.get('status') != 'CONVERTED' or type(e.get('entries')) is not int
            or e.get('entries') != 1 or e.get('no_reversal') is not True):
        reasons.append('REVIEW_HISTORY')
    cid = e.get('client_id')
    if not valid_client_id(cid):
        reasons.append('BAD_CLIENT_ID')
    if (e.get('counter') != counter or e.get('visit_client_id') != cid
            or e.get('unambiguous_visit') is not True):
        reasons.append('REVIEW_VISIT')
    try:
        visit, created, first = map(timestamp, (e['visit'], e['created'], e['first']))
        if not visit <= created <= first < now:
            reasons.append('TIME_ORDER')
        if first < start:
            reasons.append('HISTORICAL')
        if now - visit >= timedelta(days=max_visit_age_days):
            reasons.append('VISIT_TOO_OLD')
        unix_seconds(e['first'])
    except (KeyError, ValueError, AttributeError, TypeError, OverflowError):
        reasons.append('INVALID_TIME')
    if not all(e.get(k) is True for k in BUSINESS_RULES):
        reasons.append('REVIEW_RULES')
    return reasons


def inspect_event(e, counter, start, now, max_visit_age_days=20):
    reasons = event_reasons(e, counter, start, now, max_visit_age_days)
    return reasons[0] if reasons else 'READY'


def packet(counter, cid, first):
    """Build the local representation in memory; never open a socket or a file."""
    stream = io.StringIO(newline='')
    writer = csv.writer(stream)
    writer.writerow(['ClientId', 'Target', 'DateTime'])
    writer.writerow([cid, TARGET, unix_seconds(first)])
    return (f'/management/v1/counter/{counter}/offline_conversions/upload',
            {'file': ('offline.csv', stream.getvalue().encode(), 'text/csv')})


def simulate(outcome):
    if outcome == 'timeout':
        raise TimeoutError()
    if outcome == 'rejected':
        return 'REJECTED'
    return 'SIMULATED'


def _digest(secret, *parts):
    return hmac.new(secret, json.dumps(parts, separators=(',', ':')).encode(),
                    hashlib.sha256).hexdigest()


def _context(con, secret, portal, counter, namespace):
    con.execute('CREATE TABLE IF NOT EXISTS dry_meta (id INTEGER PRIMARY KEY, tag TEXT)')
    con.execute('INSERT OR IGNORE INTO dry_meta VALUES(1,?)', (_digest(secret, 'key-check'),))
    if con.execute('SELECT tag FROM dry_meta WHERE id=1').fetchone()[0] != _digest(secret, 'key-check'):
        raise BridgeError('JOURNAL_KEY_MISMATCH')
    con.execute('CREATE TABLE IF NOT EXISTS dry_context (name TEXT PRIMARY KEY,value TEXT NOT NULL)')
    for name, value in (('namespace', namespace), ('mode', 'DRY_RUN'),
                        ('portal', _digest(secret, portal)), ('counter', counter)):
        con.execute('INSERT OR IGNORE INTO dry_context VALUES(?,?)', (name, value))
        if con.execute('SELECT value FROM dry_context WHERE name=?', (name,)).fetchone()[0] != value:
            raise BridgeError('JOURNAL_CONTEXT_MISMATCH')


def validate_journal(db, secret, portal, counter, namespace):
    """Read-only preflight before fetching real sources; never adopts another DB."""
    if str(db) == ':memory:' or not Path(db).exists() or not Path(db).stat().st_size:
        return
    check = None
    try:
        check = sqlite3.connect(Path(db).resolve().as_uri() + '?mode=ro', uri=True)
        if check.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
            raise BridgeError('JOURNAL_INTEGRITY_FAILED')
        tables = {row[0] for row in check.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if tables and 'dry_meta' not in tables:
            raise BridgeError('FOREIGN_JOURNAL')
        if 'dry_events' in tables and 'dry_context' not in tables:
            raise BridgeError('JOURNAL_NAMESPACE_MISSING')
        if 'dry_meta' in tables:
            tag = check.execute('SELECT tag FROM dry_meta WHERE id=1').fetchone()
            if not tag or tag[0] != _digest(secret, 'key-check'):
                raise BridgeError('JOURNAL_KEY_MISMATCH')
        if 'dry_context' in tables:
            context = dict(check.execute('SELECT name,value FROM dry_context'))
            expected = {'namespace': namespace, 'mode': 'DRY_RUN',
                        'portal': _digest(secret, portal.strip().lower()), 'counter': counter}
            if any(context.get(k) != v for k, v in expected.items()):
                raise BridgeError('JOURNAL_CONTEXT_MISMATCH')
    except sqlite3.Error:
        raise BridgeError('JOURNAL_UNAVAILABLE') from None
    finally:
        if check:
            check.close()


def run(events, db, secret, portal, counter, start, now=None, outcome='ok', *,
        namespace='LEGACY_DRY_RUN', checkpoint_upper=None, max_visit_age_days=20):
    now = now or datetime.now(timezone.utc)
    if (not isinstance(secret, bytes) or len(secret) < 32 or not isinstance(portal, str)
            or not portal.strip() or not isinstance(counter, str)
            or not re.fullmatch('[1-9][0-9]*', counter) or outcome not in ('ok', 'timeout', 'rejected')
            or not isinstance(now, datetime) or now.utcoffset() is None
            or namespace not in ('LEGACY_DRY_RUN', 'MOCK', 'HISTORICAL', 'LIVE_DRY_RUN')
            or type(max_visit_age_days) is not int or not 1 <= max_visit_age_days <= 20):
        raise BridgeError('INVALID_CONFIGURATION')
    try:
        lower = timestamp(start)
        upper = timestamp(checkpoint_upper) if checkpoint_upper else None
        if lower > now or upper and upper > now:
            raise ValueError()
    except (ValueError, TypeError, AttributeError):
        raise BridgeError('INVALID_CONFIGURATION') from None
    portal = portal.strip().lower()
    groups, counts = {}, Counter()
    total = 0
    # Fully consume/validate input before opening SQLite. Malformed JSON cannot partly commit.
    for e in events:
        total += 1
        if not isinstance(e, dict):
            counts['INVALID_ROW'] += 1
            continue
        request = e.get('request_key')
        if not isinstance(request, str) or not request.strip():
            counts['NO_REQUEST_KEY'] += 1
            continue
        key = _digest(secret, 'event', portal, request.strip(), TARGET)
        decision = inspect_event(e, counter, lower, now, max_visit_age_days)
        try:
            fingerprint = _digest(secret, 'payload', counter, e.get('client_id'), unix_seconds(e['first']))
        except (ValueError, TypeError, KeyError):
            fingerprint = _digest(secret, 'invalid-payload')
        groups.setdefault(key, []).append((decision, fingerprint, e))

    con = None
    try:
        validate_journal(db, secret, portal, counter, namespace)
        con = sqlite3.connect(db, timeout=15)
        with con:
            con.execute('BEGIN IMMEDIATE')
            _context(con, secret, portal, counter, namespace)
            con.execute('''CREATE TABLE IF NOT EXISTS dry_events (
                event_key TEXT PRIMARY KEY, fingerprint TEXT, event_time INTEGER,
                rule_version TEXT, state TEXT, checked_at TEXT)''')
            con.execute('''CREATE TABLE IF NOT EXISTS dry_decisions (
                event_key TEXT PRIMARY KEY, decision TEXT NOT NULL, checked_at TEXT NOT NULL)''')
            con.execute('CREATE TABLE IF NOT EXISTS dry_checkpoint (id INTEGER PRIMARY KEY, upper TEXT)')
            if con.execute("SELECT 1 FROM dry_events WHERE state NOT IN "
                           "('RESERVED','SIMULATED','REJECTED','UNKNOWN_DELIVERY','REVIEW_REQUIRED') LIMIT 1").fetchone():
                raise BridgeError('FOREIGN_EVENT_STATE')
            con.execute('''CREATE TABLE IF NOT EXISTS dry_runs (
                id INTEGER PRIMARY KEY, checked_at TEXT, namespace TEXT, rows INTEGER,
                sent INTEGER NOT NULL CHECK(sent=0), counts TEXT)''')
            con.execute('''CREATE TABLE IF NOT EXISTS dry_audit (
                run_id INTEGER, event_key TEXT, decision TEXT,
                PRIMARY KEY(run_id,event_key))''')
            if upper:
                previous = con.execute('SELECT upper FROM dry_checkpoint WHERE id=1').fetchone()
                if previous and timestamp(previous[0]) > upper:
                    raise BridgeError('CHECKPOINT_REGRESSION')
            con.execute("UPDATE dry_events SET state='UNKNOWN_DELIVERY' WHERE state='RESERVED'")
            run_id = con.execute('INSERT INTO dry_runs(checked_at,namespace,rows,sent) VALUES(?,?,?,0)',
                                 (now.isoformat(), namespace, total)).lastrowid
            for key, items in groups.items():
                previous = con.execute('SELECT fingerprint,state FROM dry_events WHERE event_key=?',
                                       (key,)).fetchone()
                if len({(d, f) for d, f, _ in items}) != 1:
                    decision = 'CONFLICT'
                    counts['CONFLICT'] += len(items)
                    if previous:
                        con.execute("UPDATE dry_events SET state='REVIEW_REQUIRED',checked_at=? WHERE event_key=?",
                                    (now.isoformat(), key))
                else:
                    decision, fingerprint, row = items[0]
                    counts['DUPLICATE_INPUT'] += len(items) - 1
                    if decision != 'READY':
                        counts[decision] += 1
                        if previous:
                            con.execute("UPDATE dry_events SET state='REVIEW_REQUIRED',checked_at=? WHERE event_key=?",
                                        (now.isoformat(), key))
                    elif previous:
                        decision = ('CHANGED' if previous[0] != fingerprint else
                                    'ALREADY_SIMULATED' if previous[1] == 'SIMULATED' else 'HELD')
                        counts[decision] += 1
                        if previous[0] != fingerprint:
                            con.execute("UPDATE dry_events SET state='REVIEW_REQUIRED',checked_at=? WHERE event_key=?",
                                        (now.isoformat(), key))
                    else:
                        con.execute('INSERT INTO dry_events VALUES (?,?,?,?,?,?)',
                                    (key, fingerprint, unix_seconds(row['first']), VERSION,
                                     'RESERVED', now.isoformat()))
                        packet(counter, row['client_id'], row['first'])
                        try:
                            state = simulate(outcome)
                        except TimeoutError:
                            state = 'UNKNOWN_DELIVERY'
                        con.execute('UPDATE dry_events SET state=? WHERE event_key=?', (state, key))
                        counts[state] += 1
                        decision = state
                con.execute('INSERT OR REPLACE INTO dry_decisions VALUES (?,?,?)',
                            (key, decision, now.isoformat()))
                con.execute('INSERT INTO dry_audit VALUES (?,?,?)', (run_id, key, decision))
            if upper:
                con.execute('INSERT OR REPLACE INTO dry_checkpoint VALUES(1,?)', (upper.isoformat(),))
            con.execute('UPDATE dry_runs SET counts=? WHERE id=?',
                        (json.dumps(dict(counts), sort_keys=True), run_id))
    except sqlite3.Error:
        raise BridgeError('JOURNAL_UNAVAILABLE') from None
    finally:
        if con:
            con.close()
    return {'mode': 'DRY_RUN', 'rows': total, 'sent': 0,
            'counts': {k: v for k, v in counts.items() if v}}
