"""ACC-005. Offline rehearsal only. No HTTP client or credentials."""
import csv
import hashlib
import hmac
import io
import json
import re
import sqlite3
from collections import Counter
from datetime import datetime, timedelta, timezone

TARGET = 'mikizol_qualified_lead'
VERSION = '005.1'


def timestamp(value):
    dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if dt.utcoffset() is None:
        raise ValueError('timezone required')
    return dt.astimezone(timezone.utc)


def inspect_event(e, counter, start, now):
    if e.get('business') != 'MIKIZOL' or e.get('confidence') != 'CONFIRMED':
        return 'OUT_OF_SCOPE'
    if not all(e.get(k) is True for k in (
            'history_complete', 'manager_confirmed', 'unique_request',
            'commercial', 'no_reversal', 'sender_exclusive', 'never_sent')):
        return 'REVIEW_RULES'
    if e.get('status') != 'CONVERTED' or e.get('entries') != 1:
        return 'REVIEW_HISTORY'
    cid = e.get('client_id')
    if not isinstance(cid, str) or not re.fullmatch('[0-9]{6,25}', cid) or not cid.strip('0'):
        return 'BAD_CLIENT_ID'
    if (e.get('counter') != counter or e.get('visit_client_id') != cid
            or e.get('unambiguous_visit') is not True):
        return 'REVIEW_VISIT'
    try:
        visit, created, first = map(timestamp, (e['visit'], e['created'], e['first']))
    except (KeyError, ValueError, AttributeError, TypeError, OverflowError):
        return 'INVALID_TIME'
    if not visit <= created <= first < now:
        return 'TIME_ORDER'
    if first < start:
        return 'HISTORICAL'
    if now - visit >= timedelta(days=20):
        return 'VISIT_TOO_OLD'
    return 'READY'


def packet(counter, cid, first):
    """Return a local multipart representation, never write a file."""
    stream = io.StringIO(newline='')
    writer = csv.writer(stream)
    writer.writerow(['ClientId', 'Target', 'DateTime'])
    writer.writerow([cid, TARGET, int(timestamp(first).timestamp())])
    return (f'/management/v1/counter/{counter}/offline_conversions/upload',
            {'file': ('offline.csv', stream.getvalue().encode(), 'text/csv')})


def simulate(outcome):
    # Deliberately no live transport in ACC-005.
    if outcome == 'timeout':
        raise TimeoutError()
    if outcome == 'rejected':
        return 'REJECTED'
    return 'SIMULATED'


def run(events, db, secret, portal, counter, start, now=None, outcome='ok'):
    now = now or datetime.now(timezone.utc)
    if (len(secret) < 32 or not portal.strip() or not re.fullmatch('[1-9][0-9]*', counter)
            or outcome not in ('ok', 'timeout', 'rejected') or now.utcoffset() is None):
        raise ValueError('invalid configuration')
    start = timestamp(start)
    def digest(*parts):
        return hmac.new(secret, json.dumps(parts, separators=(',', ':')).encode(),
                        hashlib.sha256).hexdigest()

    groups = {}
    counts = Counter()
    total = 0
    for e in events:
        total += 1
        if not isinstance(e, dict):
            counts['INVALID_ROW'] += 1
            continue
        request = e.get('request_key')
        if not isinstance(request, str) or not request.strip():
            counts['NO_REQUEST_KEY'] += 1
            continue
        key = digest('event', portal.strip().lower(), request.strip(), TARGET)
        decision = inspect_event(e, counter, start, now)
        fingerprint = digest('payload', counter, e.get('client_id'), e.get('first'))
        groups.setdefault(key, []).append((decision, fingerprint, e))

    con = sqlite3.connect(db, timeout=15)
    try:
        with con:
            con.execute('BEGIN IMMEDIATE')
            con.execute('CREATE TABLE IF NOT EXISTS dry_meta (id INTEGER PRIMARY KEY, tag TEXT)')
            con.execute('INSERT OR IGNORE INTO dry_meta VALUES(1,?)', (digest('key-check'),))
            if con.execute('SELECT tag FROM dry_meta WHERE id=1').fetchone()[0] != digest('key-check'):
                raise ValueError('journal key mismatch')
            con.execute('''CREATE TABLE IF NOT EXISTS dry_events (
                event_key TEXT PRIMARY KEY, fingerprint TEXT, event_time INTEGER,
                rule_version TEXT, state TEXT, checked_at TEXT)''')
            for key, items in groups.items():
                if len({(d, f) for d, f, _ in items}) != 1:
                    counts['CONFLICT'] += len(items)
                    continue
                decision, fingerprint, row = items[0]
                counts['DUPLICATE_INPUT'] += len(items) - 1
                if decision != 'READY':
                    counts[decision] += 1
                    continue
                previous = con.execute('SELECT fingerprint,state FROM dry_events WHERE event_key=?',
                                       (key,)).fetchone()
                if previous:
                    counts['CHANGED' if previous[0] != fingerprint else
                           'ALREADY_SIMULATED' if previous[1] == 'SIMULATED' else 'HELD'] += 1
                    continue
                con.execute('INSERT INTO dry_events VALUES (?,?,?,?,?,?)',
                            (key, fingerprint, int(timestamp(row['first']).timestamp()),
                             VERSION, 'RESERVED', now.isoformat()))
                path, files = packet(counter, row['client_id'], row['first'])
                try:
                    state = simulate(outcome)
                except TimeoutError:
                    state = 'UNKNOWN_DELIVERY'
                con.execute('UPDATE dry_events SET state=? WHERE event_key=?', (state, key))
                counts[state] += 1
    finally:
        con.close()
    return {'mode': 'DRY_RUN', 'rows': total, 'sent': 0,
            'counts': {k: v for k, v in counts.items() if v}}
