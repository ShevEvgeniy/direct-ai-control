"""Durable delivery ledger, separate from every DRY_RUN journal."""
import re
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path

from .config import outside_git
from .core import _digest, timestamp
from .delivery import API_STATES, Candidate, DeliveryError, Reconciliation, RecoveryEvidence

TABLES = {'delivery_meta', 'delivery_control', 'delivery_events', 'delivery_attempts', 'delivery_audit', 'delivery_pilot'}
ERRORS = {'TIMEOUT', 'CONNECTION_LOST', 'TRANSPORT_ERROR', 'INVALID_RESPONSE',
          'MISSING_UPLOAD_ID', 'UPLOAD_ID_MISMATCH', 'NETWORK_DISABLED', 'INVALID_CSV',
          'REDIRECT_BLOCKED', 'HTTP_ERROR', 'HTTP_400', 'HTTP_401', 'HTTP_403',
          'HTTP_429', 'HTTP_500', 'HTTP_502', 'HTTP_503', 'HTTP_504'}
BLOCKERS = {'T0_UNAPPROVED', 'TARGET_MISMATCH', 'T0_IN_FUTURE', 'LIVE_NOT_RELEASED',
            'OUT_OF_SCOPE', 'TRANSFER_ORIGIN_UNPROVEN', 'INCOMPLETE_HISTORY',
            'REVIEW_HISTORY', 'BAD_CLIENT_ID', 'REVIEW_VISIT', 'TIME_ORDER',
            'HISTORICAL', 'VISIT_TOO_OLD', 'INVALID_TIME', 'REVIEW_RULES',
            'PRE_T0_CREATION_OR_QUALIFICATION', 'PILOT_EVIDENCE_REQUIRED',
            'PILOT_AUTHORIZATION_INVALID', 'PILOT_EVENT_MISMATCH'}


def error_code(value):
    return value if isinstance(value, str) and value in ERRORS else 'TRANSPORT_ERROR'


class DeliveryJournal:
    def __init__(self, path, policy):
        if str(path) == ':memory:':
            raise DeliveryError('PERSISTENT_JOURNAL_REQUIRED')
        self.path, self.policy = outside_git(path), policy
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.anchor = self.path.with_name(self.path.name + '.identity')
        self.journal_id = None
        if self.anchor.exists() and not self.path.exists():
            raise DeliveryError('DELIVERY_JOURNAL_MISSING')
        with self._tx(initial=True):
            pass

    @contextmanager
    def _tx(self, *, initial=False):
        con = None
        try:
            if not initial and (not self.path.exists() or not self.anchor.exists()):
                raise DeliveryError('DELIVERY_JOURNAL_MISSING')
            con = sqlite3.connect(self.path.resolve().as_uri() + ('?mode=rwc' if initial else '?mode=rw'),
                                  uri=True, timeout=15, isolation_level=None)
            con.row_factory = sqlite3.Row
            con.execute('PRAGMA foreign_keys=ON')
            con.execute('PRAGMA synchronous=FULL')
            con.execute('BEGIN IMMEDIATE')
            tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if tables - TABLES:
                raise DeliveryError('FOREIGN_DELIVERY_JOURNAL')
            if con.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
                raise DeliveryError('DELIVERY_INTEGRITY_FAILED')
            fresh = not tables
            if fresh and self.anchor.exists():
                raise DeliveryError('DELIVERY_JOURNAL_REPLACED')
            if not fresh and not self.anchor.exists():
                # Existing pre-review ledgers require an explicit migration.
                raise DeliveryError('DELIVERY_IDENTITY_MIGRATION_REQUIRED')
            self._schema(con)
            if fresh:
                identity = uuid.uuid4().hex
                con.execute('INSERT INTO delivery_meta VALUES(?,?)', ('journal_id', identity))
                # Exclusive file creation plus SQLite serialization. A crash
                # before commit leaves an orphan anchor and fails closed.
                with self.anchor.open('x', encoding='ascii') as stream:
                    stream.write(identity)
                    stream.flush()
                    import os
                    os.fsync(stream.fileno())
            else:
                row = con.execute("SELECT value FROM delivery_meta WHERE name='journal_id'").fetchone()
                identity = row[0] if row else None
            if (not isinstance(identity, str) or not re.fullmatch('[a-f0-9]{32}', identity)
                    or self.anchor.read_text(encoding='ascii') != identity
                    or self.journal_id is not None and identity != self.journal_id):
                raise DeliveryError('DELIVERY_JOURNAL_REPLACED')
            self.journal_id = identity
            expected = {'schema': '1', 'key': _digest(self.policy.secret, 'delivery-key-check'),
                        'portal': _digest(self.policy.secret, self.policy.portal.strip().lower()),
                        'counter': self.policy.counter_id, 'target': self.policy.target,
                        'namespace': self.policy.namespace,
                        't0': timestamp(self.policy.t0).isoformat() if self.policy.t0 else 'UNAPPROVED',
                        't0_approved': str(self.policy.t0_approved), 'mode': self.policy.mode}
            for key, value in expected.items():
                if fresh:
                    con.execute('INSERT INTO delivery_meta VALUES(?,?)', (key, value))
                actual = con.execute('SELECT value FROM delivery_meta WHERE name=?', (key,)).fetchone()
                if actual is None or actual[0] != value:
                    raise DeliveryError('DELIVERY_CONTEXT_MISMATCH')
            yield con
            con.commit()
        except (sqlite3.Error, OSError, UnicodeError):
            if con:
                con.rollback()
            raise DeliveryError('DELIVERY_JOURNAL_UNAVAILABLE') from None
        except BaseException:
            if con:
                con.rollback()
            raise
        finally:
            if con:
                con.close()

    @staticmethod
    def _schema(con):
        # No executescript: it would implicitly commit an active transaction.
        statements = (
            'CREATE TABLE IF NOT EXISTS delivery_meta(name TEXT PRIMARY KEY,value TEXT NOT NULL)',
            '''CREATE TABLE IF NOT EXISTS delivery_pilot(
                id INTEGER PRIMARY KEY CHECK(id=1), authorization_tag TEXT NOT NULL,
                event_key TEXT NOT NULL, fingerprint TEXT NOT NULL,
                not_before TEXT NOT NULL, expires_at TEXT NOT NULL,
                consumed_attempt TEXT, consumed_at TEXT)''',
            'CREATE TABLE IF NOT EXISTS delivery_control(id INTEGER PRIMARY KEY CHECK(id=1),stopped INTEGER NOT NULL,reason TEXT)',
            '''CREATE TABLE IF NOT EXISTS delivery_events(
                event_key TEXT PRIMARY KEY, attempt_id TEXT, counter_id TEXT NOT NULL,
                target TEXT NOT NULL, qualification_time INTEGER, created_at TEXT NOT NULL,
                attempted_at TEXT, upload_id TEXT UNIQUE, delivery_status TEXT NOT NULL,
                processing_status TEXT, reconciliation_status TEXT NOT NULL DEFAULT 'PENDING',
                payload_fingerprint TEXT, retry_count INTEGER NOT NULL DEFAULT 0,
                safe_error_code TEXT, updated_at TEXT NOT NULL, lease_until TEXT,
                review_required INTEGER NOT NULL DEFAULT 0, source_quantity INTEGER,
                line_quantity INTEGER, linked_quantity INTEGER, next_check_at TEXT,
                poll_until TEXT, poll_count INTEGER NOT NULL DEFAULT 0,
                evidence_tag TEXT, ad_attribution_status TEXT NOT NULL DEFAULT 'UNKNOWN',
                rule_version TEXT NOT NULL DEFAULT 'ACC005.3/ACC006.2.1',recovery_tag TEXT)''',
            'CREATE INDEX IF NOT EXISTS delivery_payload ON delivery_events(payload_fingerprint)',
            '''CREATE TABLE IF NOT EXISTS delivery_attempts(
                attempt_id TEXT PRIMARY KEY,event_key TEXT NOT NULL REFERENCES delivery_events(event_key),
                created_at TEXT NOT NULL,attempted_at TEXT,upload_id TEXT,
                status TEXT NOT NULL,safe_error_code TEXT,updated_at TEXT NOT NULL)''',
            '''CREATE TABLE IF NOT EXISTS delivery_audit(
                event_key TEXT NOT NULL REFERENCES delivery_events(event_key),
                previous_status TEXT,status TEXT NOT NULL,code TEXT,updated_at TEXT NOT NULL)''',
        )
        for statement in statements:
            con.execute(statement)
        con.execute('INSERT OR IGNORE INTO delivery_control VALUES(1,0,NULL)')

    @staticmethod
    def _row(con, key):
        row = con.execute('SELECT * FROM delivery_events WHERE event_key=?', (key,)).fetchone()
        if row is None:
            raise DeliveryError('DELIVERY_EVENT_NOT_FOUND')
        return dict(row)

    @staticmethod
    def _audit(con, key, previous, state, code, now):
        con.execute('INSERT INTO delivery_audit VALUES(?,?,?,?,?)',
                    (key, previous, state, code, now.isoformat()))

    def get(self, key):
        with self._tx() as con:
            return self._row(con, key)

    def stop(self):
        with self._tx() as con:
            con.execute("UPDATE delivery_control SET stopped=1,reason='OPERATOR_STOP' WHERE id=1")

    def resume(self):
        """Explicitly clears ONLY the global stop, never an event hold or attempt."""
        with self._tx() as con:
            con.execute('UPDATE delivery_control SET stopped=0,reason=NULL WHERE id=1')

    def _hold(self, con, row, code, now):
        state = row['delivery_status'] if row['delivery_status'] in ('SENDING', 'UNKNOWN_DELIVERY') else 'REVIEW_REQUIRED'
        con.execute("UPDATE delivery_events SET review_required=1,reconciliation_status='REVIEW',"
                    'delivery_status=?,safe_error_code=?,updated_at=? WHERE event_key=?',
                    (state, code, now.isoformat(), row['event_key']))
        self._audit(con, row['event_key'], row['delivery_status'], state, code, now)

    def reserve(self, candidate, now):
        """Return (record, reservation attempt). One contender can receive a token."""
        if (not isinstance(candidate, Candidate)
                or not isinstance(candidate.event_key, str) or not re.fullmatch('[a-f0-9]{64}', candidate.event_key)
                or candidate.fingerprint is not None and (not isinstance(candidate.fingerprint, str)
                    or not re.fullmatch('[a-f0-9]{64}', candidate.fingerprint))
                or candidate.qualification_time is not None and (type(candidate.qualification_time) is not int
                    or candidate.qualification_time < 0)
                or type(candidate.invalidates_existing) is not bool
                or any(not isinstance(c, str) or c not in BLOCKERS for c in candidate.blockers)):
            raise DeliveryError('INVALID_DELIVERY_CANDIDATE')
        key = candidate.event_key
        with self._tx() as con:
            old = con.execute('SELECT * FROM delivery_events WHERE event_key=?', (key,)).fetchone()
            code = candidate.blockers[0] if candidate.blockers else None
            if con.execute('SELECT stopped FROM delivery_control WHERE id=1').fetchone()[0]:
                code = 'OPERATOR_STOP'
            if old:
                old = dict(old)
                if old['payload_fingerprint'] and candidate.fingerprint != old['payload_fingerprint']:
                    self._hold(con, old, 'CRM_PAYLOAD_CHANGED', now)
                    return self._row(con, key), None
                if candidate.invalidates_existing and old['attempt_id']:
                    self._hold(con, old, 'QUALIFICATION_REVOKED_OR_UNPROVEN', now)
                    return self._row(con, key), None
                if old['review_required'] or old['delivery_status'] not in ('READY', 'BLOCKED'):
                    return old, None
                if old['attempt_id']:
                    attempt = con.execute('SELECT status FROM delivery_attempts WHERE attempt_id=?',
                                          (old['attempt_id'],)).fetchone()
                    if not attempt or attempt[0] != 'NOT_SENT':
                        return old, None
            else:
                con.execute('''INSERT INTO delivery_events(event_key,counter_id,target,
                    qualification_time,created_at,delivery_status,payload_fingerprint,updated_at)
                    VALUES(?,?,?,?,?,'BLOCKED',?,?)''',
                    (key, self.policy.counter_id, self.policy.target, candidate.qualification_time,
                     now.isoformat(), candidate.fingerprint, now.isoformat()))
            if code:
                con.execute("UPDATE delivery_events SET delivery_status='BLOCKED',safe_error_code=?,updated_at=? WHERE event_key=?",
                            (code, now.isoformat(), key))
                self._audit(con, key, old['delivery_status'] if old else None, 'BLOCKED', code, now)
                return self._row(con, key), None
            other = con.execute('SELECT * FROM delivery_events WHERE payload_fingerprint=? AND event_key!=?',
                                (candidate.fingerprint, key)).fetchone()
            if other:
                self._hold(con, dict(other), 'PAYLOAD_SECOND_COLLISION', now)
                self._hold(con, self._row(con, key), 'PAYLOAD_SECOND_COLLISION', now)
                return self._row(con, key), None
            self._audit(con, key, old['delivery_status'] if old else None, 'READY', None, now)
            attempt = uuid.uuid4().hex
            retry = con.execute('SELECT count(*) FROM delivery_attempts WHERE event_key=?', (key,)).fetchone()[0]
            con.execute('''UPDATE delivery_events SET delivery_status='RESERVED',attempt_id=?,
                payload_fingerprint=?,qualification_time=?,retry_count=?,safe_error_code=NULL,
                lease_until=?,updated_at=? WHERE event_key=?''',
                (attempt, candidate.fingerprint, candidate.qualification_time, retry,
                 (now + timedelta(seconds=self.policy.lease_seconds)).isoformat(), now.isoformat(), key))
            con.execute('INSERT INTO delivery_attempts VALUES(?,?,?,NULL,NULL,?,NULL,?)',
                        (attempt, key, now.isoformat(), 'RESERVED', now.isoformat()))
            self._audit(con, key, 'READY', 'RESERVED', None, now)
            return self._row(con, key), attempt

    def bind_pilot(self, authorization, now):
        from .pilot import PilotAuthorization
        if not isinstance(authorization, PilotAuthorization):
            raise DeliveryError('PILOT_AUTHORIZATION_INVALID')
        with self._tx() as con:
            authorization.validate(self.policy, self.journal_id, now)
            tag = authorization.tag(self.policy.secret)
            old = con.execute('SELECT * FROM delivery_pilot WHERE id=1').fetchone()
            if old and old['authorization_tag'] != tag:
                raise DeliveryError('PILOT_AUTHORIZATION_ALREADY_BOUND')
            if not old:
                if con.execute('SELECT 1 FROM delivery_attempts LIMIT 1').fetchone():
                    raise DeliveryError('PILOT_FRESH_JOURNAL_REQUIRED')
                con.execute('INSERT INTO delivery_pilot VALUES(1,?,?,?,?,?,NULL,NULL)',
                            (tag, authorization.event_key, authorization.fingerprint,
                             timestamp(authorization.not_before).isoformat(),
                             timestamp(authorization.expires_at).isoformat()))

    def begin_sending(self, key, attempt, now):
        with self._tx() as con:
            row = self._row(con, key)
            if row['attempt_id'] != attempt or row['delivery_status'] != 'RESERVED':
                return False
            if row['lease_until'] and timestamp(row['lease_until']) <= now:
                return False
            if con.execute('SELECT stopped FROM delivery_control WHERE id=1').fetchone()[0]:
                con.execute("UPDATE delivery_events SET delivery_status='BLOCKED',safe_error_code='OPERATOR_STOP',updated_at=? WHERE event_key=?", (now.isoformat(), key))
                con.execute("UPDATE delivery_attempts SET status='NOT_SENT',updated_at=? WHERE attempt_id=?", (now.isoformat(), attempt))
                self._audit(con, key, 'RESERVED', 'BLOCKED', 'OPERATOR_STOP', now)
                return False
            if self.policy.mode == 'SINGLE_EVENT_PILOT':
                pilot = con.execute('SELECT * FROM delivery_pilot WHERE id=1').fetchone()
                used_path = self.path.with_name(self.path.name + '.pilot-used')
                if (not pilot or pilot['event_key'] != key
                        or pilot['fingerprint'] != row['payload_fingerprint']
                        or not timestamp(pilot['not_before']) <= now < timestamp(pilot['expires_at'])
                        or pilot['consumed_attempt'] is not None or used_path.exists()):
                    self._hold(con, row, 'PILOT_BUDGET_OR_AUTHORIZATION', now)
                    return False
                # A monotonic sidecar also blocks restoring a pre-attempt DB
                # snapshot while preserving the live directory. Lost evidence
                # is never interpreted as permission to grant another budget.
                with used_path.open('x', encoding='ascii') as stream:
                    stream.write(pilot['authorization_tag'] + ':' + attempt)
                    stream.flush()
                    import os
                    os.fsync(stream.fileno())
                con.execute('UPDATE delivery_pilot SET consumed_attempt=?,consumed_at=? WHERE id=1',
                            (attempt, now.isoformat()))
            con.execute("UPDATE delivery_events SET delivery_status='SENDING',attempted_at=?,updated_at=? WHERE event_key=?",
                        (now.isoformat(), now.isoformat(), key))
            con.execute("UPDATE delivery_attempts SET status='SENDING',attempted_at=?,updated_at=? WHERE attempt_id=?",
                        (now.isoformat(), now.isoformat(), attempt))
            self._audit(con, key, 'RESERVED', 'SENDING', None, now)
            return True

    def upload_error(self, key, attempt, code, uncertain, now):
        code = error_code(code)
        with self._tx() as con:
            row = self._row(con, key)
            if row['attempt_id'] != attempt:
                raise DeliveryError('DELIVERY_ATTEMPT_MISMATCH')
            state = 'UNKNOWN_DELIVERY' if uncertain else 'BLOCKED' if code in ('HTTP_401', 'HTTP_403') else 'REVIEW_REQUIRED'
            con.execute('UPDATE delivery_events SET delivery_status=?,safe_error_code=?,lease_until=NULL,updated_at=? WHERE event_key=?',
                        (state, code, now.isoformat(), key))
            con.execute('UPDATE delivery_attempts SET status=?,safe_error_code=?,updated_at=? WHERE attempt_id=?',
                        (state, code, now.isoformat(), attempt))
            if code in ('HTTP_401', 'HTTP_403'):
                con.execute('UPDATE delivery_control SET stopped=1,reason=? WHERE id=1', (code,))
            self._audit(con, key, row['delivery_status'], state, code, now)

    def receipt(self, key, receipt, now, *, attempt=None, recovery=None):
        with self._tx() as con:
            row = self._row(con, key)
            if attempt is not None and attempt != row['attempt_id']:
                raise DeliveryError('DELIVERY_ATTEMPT_MISMATCH')
            if not row['attempt_id']:
                raise DeliveryError('DELIVERY_ATTEMPT_REQUIRED')
            last_attempt = con.execute('SELECT status FROM delivery_attempts WHERE attempt_id=?',
                                       (row['attempt_id'],)).fetchone()
            if not last_attempt or last_attempt[0] in ('RESERVED', 'NOT_SENT', 'BLOCKED'):
                raise DeliveryError('RECEIPT_BEFORE_SENDING')
            if row['delivery_status'] == 'UNKNOWN_DELIVERY' and not row['upload_id'] and recovery is None:
                raise DeliveryError('RECOVERY_EVIDENCE_REQUIRED')
            recovery_tag = row['recovery_tag']
            if recovery is not None:
                if (not isinstance(recovery, RecoveryEvidence)
                        or row['delivery_status'] != 'UNKNOWN_DELIVERY'
                        or recovery.upload_id != receipt.upload_id
                        or not isinstance(recovery.evidence_ref, str) or not 1 <= len(recovery.evidence_ref) <= 256
                        or not all(getattr(recovery, name) is True for name in (
                            'event_matches', 'payload_matches', 'counter_matches', 'target_matches'))):
                    raise DeliveryError('RECOVERY_EVIDENCE_REQUIRED')
                recovery_tag = _digest(self.policy.secret, 'recovery', recovery.evidence_ref)
            if (not isinstance(receipt.upload_id, str)
                    or not re.fullmatch('[1-9][0-9]{0,19}', receipt.upload_id)):
                raise DeliveryError('INVALID_RECEIPT')
            if row['upload_id'] and receipt.upload_id != row['upload_id']:
                self._hold(con, row, 'UPLOAD_ID_MISMATCH', now)
                return self._row(con, key)
            duplicate = con.execute('SELECT event_key FROM delivery_events WHERE upload_id=? AND event_key!=?',
                                    (receipt.upload_id, key)).fetchone()
            if duplicate:
                self._hold(con, self._row(con, duplicate[0]), 'UPLOAD_ID_REUSED', now)
                con.execute("UPDATE delivery_events SET delivery_status='UNKNOWN_DELIVERY',review_required=1,"
                            "reconciliation_status='REVIEW',safe_error_code='UPLOAD_ID_REUSED',updated_at=? WHERE event_key=?",
                            (now.isoformat(), key))
                con.execute("UPDATE delivery_attempts SET status='UNKNOWN_DELIVERY',safe_error_code='UPLOAD_ID_REUSED',updated_at=? WHERE attempt_id=?",
                            (now.isoformat(), row['attempt_id']))
                self._audit(con, key, row['delivery_status'], 'UNKNOWN_DELIVERY', 'UPLOAD_ID_REUSED', now)
                return self._row(con, key)
            status = receipt.processing_status
            code = None
            valid = (receipt.valid is True and status in API_STATES and all(
                v is None or type(v) is int and v >= 0
                for v in (receipt.source_quantity, receipt.line_quantity, receipt.linked_quantity)))
            state = ('UPLOADED' if status in ('PREPARED', 'UPLOADED') else status) if valid else 'UNKNOWN_DELIVERY'
            review = bool(row['review_required'])
            if not valid:
                code = 'INVALID_RESPONSE'
            if status == 'PROCESSED' and (receipt.source_quantity != 1 or receipt.line_quantity != 1):
                review, code = True, 'PARTIAL_OR_UNKNOWN_VALIDATION'
            if row['processing_status'] == 'PROCESSED' and status in ('PREPARED', 'UPLOADED'):
                review, code = True, 'STATUS_REGRESSION'
            if review:
                state = 'REVIEW_REQUIRED'
            if row['delivery_status'] == 'RECONCILED' and not review and status == 'PROCESSED':
                state = 'RECONCILED'
            counts = tuple(v if type(v) is int and v >= 0 else None for v in (
                receipt.source_quantity, receipt.line_quantity, receipt.linked_quantity))
            con.execute('''UPDATE delivery_events SET upload_id=?,delivery_status=?,processing_status=?,
                source_quantity=?,line_quantity=?,linked_quantity=?,review_required=?,
                reconciliation_status=?,safe_error_code=?,lease_until=NULL,poll_until=NULL,
                next_check_at=?,updated_at=?,recovery_tag=? WHERE event_key=?''',
                (receipt.upload_id, state, status if status in API_STATES else None,
                 *counts, int(review),
                 'REVIEW' if review else row['reconciliation_status'], code,
                 (now + timedelta(seconds=5)).isoformat() if status in ('PREPARED', 'UPLOADED') else None,
                 now.isoformat(), recovery_tag, key))
            con.execute('UPDATE delivery_attempts SET upload_id=?,status=?,safe_error_code=?,updated_at=? WHERE attempt_id=?',
                        (receipt.upload_id, state, code, now.isoformat(), row['attempt_id']))
            self._audit(con, key, row['delivery_status'], state, code, now)
            return self._row(con, key)

    def claim_poll(self, key, now):
        with self._tx() as con:
            row = self._row(con, key)
            if (not row['upload_id'] or row['delivery_status'] == 'RECONCILED'
                    or row['poll_until'] and timestamp(row['poll_until']) > now
                    or row['next_check_at'] and timestamp(row['next_check_at']) > now):
                return None
            con.execute('UPDATE delivery_events SET poll_until=?,poll_count=poll_count+1 WHERE event_key=?',
                        ((now + timedelta(seconds=self.policy.lease_seconds)).isoformat(), key))
            return row['upload_id']

    def poll_error(self, key, code, delay, now):
        code = error_code(code)
        with self._tx() as con:
            row = self._row(con, key)
            if code == 'UPLOAD_ID_MISMATCH':
                self._hold(con, row, code, now)
            con.execute('UPDATE delivery_events SET safe_error_code=?,next_check_at=?,poll_until=NULL,updated_at=? WHERE event_key=?',
                        (code, (now + timedelta(seconds=max(1, min(60, delay)))).isoformat(), now.isoformat(), key))
            if code in ('HTTP_401', 'HTTP_403'):
                con.execute('UPDATE delivery_control SET stopped=1,reason=? WHERE id=1', (code,))

    def recover(self, now):
        counts = {'not_sent': 0, 'unknown_delivery': 0}
        with self._tx() as con:
            rows = con.execute("SELECT * FROM delivery_events WHERE delivery_status IN ('RESERVED','SENDING')").fetchall()
            for row in rows:
                row = dict(row)
                if row['lease_until'] and timestamp(row['lease_until']) > now:
                    continue
                reserved = row['delivery_status'] == 'RESERVED'
                state = 'READY' if reserved else 'UNKNOWN_DELIVERY'
                code = 'RESERVATION_EXPIRED_NOT_SENT' if reserved else 'INTERRUPTED_SENDING'
                if reserved and row['review_required']:
                    state = 'REVIEW_REQUIRED'
                con.execute('UPDATE delivery_events SET delivery_status=?,safe_error_code=?,lease_until=NULL,updated_at=? WHERE event_key=?',
                            (state, code, now.isoformat(), row['event_key']))
                con.execute('UPDATE delivery_attempts SET status=?,safe_error_code=?,updated_at=? WHERE attempt_id=?',
                            ('NOT_SENT' if reserved else 'UNKNOWN_DELIVERY', code, now.isoformat(), row['attempt_id']))
                self._audit(con, row['event_key'], row['delivery_status'], state, code, now)
                counts['not_sent' if reserved else 'unknown_delivery'] += 1
            con.execute('UPDATE delivery_events SET poll_until=NULL WHERE poll_until<=?', (now.isoformat(),))
        return counts

    def reconcile(self, key, evidence, now):
        if (not isinstance(evidence, Reconciliation) or not isinstance(evidence.evidence_ref, str)
                or not 1 <= len(evidence.evidence_ref) <= 256):
            raise DeliveryError('RECONCILIATION_EVIDENCE_REQUIRED')
        with self._tx() as con:
            row = self._row(con, key)
            if (row['delivery_status'] not in ('PROCESSED', 'RECONCILED') or row['review_required']
                    or row['source_quantity'] != 1 or row['line_quantity'] != 1
                    or evidence.upload_id != row['upload_id'] or not evidence.evidence_ref
                    or not all(getattr(evidence, name) is True for name in (
                        'crm_confirmed', 'goal_registered', 'visit_linked', 'counter_matches', 'target_matches'))
                    or evidence.ad_attributed is not None and type(evidence.ad_attributed) is not bool):
                raise DeliveryError('RECONCILIATION_EVIDENCE_REQUIRED')
            tag = _digest(self.policy.secret, 'reconciliation', evidence.evidence_ref)
            attribution = 'UNKNOWN' if evidence.ad_attributed is None else 'CONFIRMED' if evidence.ad_attributed else 'NOT_ATTRIBUTED'
            con.execute("UPDATE delivery_events SET delivery_status='RECONCILED',reconciliation_status='CONFIRMED',"
                        'evidence_tag=?,ad_attribution_status=?,updated_at=? WHERE event_key=?',
                        (tag, attribution, now.isoformat(), key))
            self._audit(con, key, row['delivery_status'], 'RECONCILED', 'EXPLICIT_EVIDENCE', now)
            return self._row(con, key)

    def summary(self):
        with self._tx() as con:
            return dict(namespace=self.policy.namespace,
                        states=dict(con.execute('SELECT delivery_status,count(*) FROM delivery_events GROUP BY delivery_status')),
                        attempts=con.execute('SELECT count(*) FROM delivery_attempts').fetchone()[0],
                        stopped=bool(con.execute('SELECT stopped FROM delivery_control WHERE id=1').fetchone()[0]),
                        real_sends=0)
