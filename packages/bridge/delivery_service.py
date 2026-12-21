"""Foreground single-event orchestration. Production release remains locked."""
from dataclasses import replace

from .delivery import DeliveryError, Receipt, RecoveryEvidence, prepare_delivery, utc_now
from .delivery_transport import TransportError


class DeliveryService:
    def __init__(self, journal, client, *, clock=utc_now, authorization=None):
        self.journal, self.client, self.clock = journal, client, clock
        self.authorization = authorization
        if authorization is not None:
            journal.bind_pilot(authorization, clock())

    def submit(self, event):
        now = self.clock()
        candidate = prepare_delivery(event, self.journal.policy, now)
        # There is intentionally no environment variable that releases this gate.
        # Only explicitly synthetic requests on .invalid portals can call a mock.
        if (self.journal.policy.namespace != 'MOCK_DELIVERY'
                or getattr(self.client, 'is_mock', False) is not True
                or event.get('synthetic') is not True):
            candidate = replace(candidate, blockers=candidate.blockers + ('LIVE_NOT_RELEASED',))
        if self.journal.policy.mode == 'SINGLE_EVENT_PILOT':
            from .pilot import PilotAuthorization, pilot_event_proven
            blocker = None
            if not isinstance(self.authorization, PilotAuthorization):
                blocker = 'PILOT_AUTHORIZATION_INVALID'
            else:
                try:
                    self.authorization.validate(self.journal.policy, self.journal.journal_id, now)
                except DeliveryError:
                    blocker = 'PILOT_AUTHORIZATION_INVALID'
                if (candidate.event_key != self.authorization.event_key
                        or candidate.fingerprint != self.authorization.fingerprint):
                    blocker = 'PILOT_EVENT_MISMATCH'
            if not pilot_event_proven(event):
                blocker = blocker or 'PILOT_EVIDENCE_REQUIRED'
            if blocker:
                candidate = replace(candidate, blockers=candidate.blockers + (blocker,))
        row, attempt = self.journal.reserve(candidate, now)
        if attempt is None or not self.journal.begin_sending(candidate.event_key, attempt, self.clock()):
            return self.journal.get(candidate.event_key)
        try:
            receipt = self.client.upload(candidate.body, now=self.clock())
        except TransportError as error:
            self.journal.upload_error(candidate.event_key, attempt, error.code, error.uncertain, self.clock())
            return self.journal.get(candidate.event_key)
        except Exception:
            self.journal.upload_error(candidate.event_key, attempt, 'TRANSPORT_ERROR', True, self.clock())
            return self.journal.get(candidate.event_key)
        if not isinstance(receipt, Receipt):
            self.journal.upload_error(candidate.event_key, attempt, 'INVALID_RESPONSE', True, self.clock())
            return self.journal.get(candidate.event_key)
        # BaseException intentionally escapes: a crash here leaves durable SENDING,
        # and recovery holds it as UNKNOWN_DELIVERY without another POST.
        try:
            return self.journal.receipt(candidate.event_key, receipt, self.clock(), attempt=attempt)
        except DeliveryError:
            # Persistence failure is never permission to send the payload again.
            self.journal.upload_error(candidate.event_key, attempt, 'TRANSPORT_ERROR', True, self.clock())
            return self.journal.get(candidate.event_key)

    def poll(self, key):
        if (self.journal.policy.namespace != 'MOCK_DELIVERY'
                or getattr(self.client, 'is_mock', False) is not True):
            return self.journal.get(key)
        upload_id = self.journal.claim_poll(key, self.clock())
        if upload_id is None:
            return self.journal.get(key)
        try:
            receipt = self.client.status(upload_id)
        except TransportError as error:
            self.journal.poll_error(key, error.code, error.retry_after, self.clock())
            return self.journal.get(key)
        except Exception:
            self.journal.poll_error(key, 'TRANSPORT_ERROR', 5, self.clock())
            return self.journal.get(key)
        if not isinstance(receipt, Receipt):
            self.journal.poll_error(key, 'INVALID_RESPONSE', 5, self.clock())
            return self.journal.get(key)
        return self.journal.receipt(key, receipt, self.clock())

    def recover(self):
        return self.journal.recover(self.clock())

    def reconcile(self, key, evidence):
        return self.journal.reconcile(key, evidence, self.clock())

    def recover_known_upload(self, key, evidence):
        """Operator-correlated upload plus a fresh status GET; never another POST.

        An aggregate timestamp/count coincidence alone is not correlation proof.
        This release permits the operation only on the explicit mock namespace.
        """
        if (self.journal.policy.namespace != 'MOCK_DELIVERY'
                or getattr(self.client, 'is_mock', False) is not True
                or not isinstance(evidence, RecoveryEvidence)
                or self.journal.get(key)['delivery_status'] != 'UNKNOWN_DELIVERY'
                or not isinstance(evidence.evidence_ref, str) or not evidence.evidence_ref
                or not all(getattr(evidence, name) is True for name in (
                    'event_matches', 'payload_matches', 'counter_matches', 'target_matches'))):
            raise DeliveryError('RECOVERY_EVIDENCE_REQUIRED')
        try:
            receipt = self.client.status(evidence.upload_id)
        except Exception:
            raise DeliveryError('RECOVERY_NOT_CONFIRMED') from None
        if not isinstance(receipt, Receipt) or receipt.valid is not True:
            raise DeliveryError('RECOVERY_NOT_CONFIRMED')
        return self.journal.receipt(key, receipt, self.clock(), recovery=evidence)
