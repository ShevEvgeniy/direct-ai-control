"""Offline delivery contracts. No configuration changes or network activation."""
from dataclasses import dataclass, field
from datetime import datetime, timezone

from .core import BridgeError, TARGET, event_reasons, packet, timestamp, unix_seconds, _digest

GOAL_ID = '735997552'
COUNTER = '64419943'
STATES = ('BLOCKED', 'READY', 'RESERVED', 'SENDING', 'UPLOADED', 'PROCESSED',
          'LINKAGE_FAILURE', 'UNKNOWN_DELIVERY', 'REVIEW_REQUIRED', 'RECONCILED')
API_STATES = ('PREPARED', 'UPLOADED', 'PROCESSED', 'LINKAGE_FAILURE')


class DeliveryError(BridgeError):
    pass


@dataclass(frozen=True)
class DeliveryPolicy:
    secret: bytes = field(repr=False)
    portal: str = field(repr=False)
    counter_id: str = COUNTER
    target: str = TARGET
    t0: str | None = None
    t0_approved: bool = False
    namespace: str = 'PRODUCTION_DELIVERY'
    dry_run: bool = True
    upload_enabled: bool = False
    lease_seconds: int = 60
    mode: str = 'TRANSPORT_REHEARSAL'

    def __post_init__(self):
        if (not isinstance(self.secret, bytes) or len(self.secret) != 32
                or not isinstance(self.portal, str) or not self.portal.strip()
                or self.counter_id != COUNTER or self.target != TARGET
                or self.mode not in ('TRANSPORT_REHEARSAL', 'SINGLE_EVENT_PILOT')
                or self.namespace not in ('PRODUCTION_DELIVERY', 'MOCK_DELIVERY')
                or self.dry_run is not True or self.upload_enabled is not False
                or type(self.t0_approved) is not bool
                or type(self.lease_seconds) is not int or not 30 <= self.lease_seconds <= 600):
            raise DeliveryError('INVALID_DELIVERY_POLICY')
        if self.t0 is not None:
            try:
                timestamp(self.t0)
            except (ValueError, TypeError, AttributeError, OverflowError):
                raise DeliveryError('INVALID_T0') from None
        if self.t0_approved and self.t0 is None:
            raise DeliveryError('INVALID_T0')
        if self.namespace == 'MOCK_DELIVERY' and not self.portal.strip().lower().endswith('.invalid'):
            raise DeliveryError('SYNTHETIC_PORTAL_REQUIRED')

    @classmethod
    def from_settings(cls, settings, environ=None):
        """Separate explicit T0; existing bridge configuration is never rewritten."""
        import os
        values = os.environ if environ is None else environ
        approved = values.get('BRIDGE_DELIVERY_T0_APPROVED', 'false')
        if approved not in ('true', 'false'):
            raise DeliveryError('INVALID_T0')
        if (values.get('BRIDGE_UPLOAD_ENABLED', 'false').lower() != 'false'
                or values.get('BRIDGE_MODE', 'DRY_RUN') != 'DRY_RUN'):
            raise DeliveryError('LIVE_NOT_RELEASED')
        return cls(settings.secret, settings.portal, settings.main_counter, settings.target,
                   values.get('BRIDGE_DELIVERY_T0') or None, approved == 'true')


@dataclass(frozen=True)
class Candidate:
    event_key: str
    fingerprint: str | None
    qualification_time: int | None
    body: bytes | None = field(default=None, repr=False)
    blockers: tuple = ()
    invalidates_existing: bool = False


def prepare_delivery(event, policy, now):
    """Narrow three-column payload, keeping source/visitor identifiers in memory."""
    if not isinstance(now, datetime) or now.utcoffset() is None or not isinstance(event, dict):
        raise DeliveryError('INVALID_DELIVERY_INPUT')
    request = event.get('request_key')
    if not isinstance(request, str) or not request.strip() or len(request) > 256:
        raise DeliveryError('CANONICAL_REQUEST_REQUIRED')
    key = _digest(policy.secret, 'event', policy.portal.strip().lower(), request.strip(), policy.target)
    blockers = []
    if not policy.t0_approved:
        blockers.append('T0_UNAPPROVED')
    if event.get('target', policy.target) != policy.target:
        blockers.append('TARGET_MISMATCH')
    lower = timestamp(policy.t0) if policy.t0 is not None else now
    if lower > now:
        blockers.append('T0_IN_FUTURE')
    blockers += event_reasons(event, policy.counter_id, lower, now, 20)
    # First-pilot policy excludes old leads qualified after the boundary too.
    try:
        if timestamp(event['created']) <= lower or timestamp(event['first']) <= lower:
            blockers.append('PRE_T0_CREATION_OR_QUALIFICATION')
    except (KeyError, ValueError, TypeError, AttributeError, OverflowError):
        pass  # INVALID_TIME is already reported by event_reasons.
    fingerprint = body = first = None
    # Even a blocked business event may have a valid payload fingerprint. It is
    # used to detect later CRM changes without storing any source identifiers.
    from .core import valid_client_id
    try:
        first = unix_seconds(event['first'])
        if valid_client_id(event.get('client_id')):
            fingerprint = _digest(policy.secret, 'payload', policy.counter_id,
                                  event['client_id'], first)
            body = packet(policy.counter_id, event['client_id'], event['first'])[1]['file'][1]
    except (KeyError, ValueError, TypeError, AttributeError, OverflowError):
        pass
    invalidates = (any(event.get(k) is not True for k in ('manager_confirmed', 'commercial', 'unique_request'))
                   or any(code in blockers for code in (
                       'OUT_OF_SCOPE', 'TRANSFER_ORIGIN_UNPROVEN', 'INCOMPLETE_HISTORY',
                       'REVIEW_HISTORY', 'BAD_CLIENT_ID', 'REVIEW_VISIT', 'TIME_ORDER',
                       'INVALID_TIME', 'TARGET_MISMATCH')))
    return Candidate(key, fingerprint, first, body, tuple(dict.fromkeys(blockers)), invalidates)


@dataclass(frozen=True)
class Receipt:
    upload_id: str
    processing_status: str | None
    source_quantity: int | None = None
    line_quantity: int | None = None
    linked_quantity: int | None = None
    valid: bool = True


@dataclass(frozen=True)
class Reconciliation:
    upload_id: str
    crm_confirmed: bool = False
    goal_registered: bool = False
    visit_linked: bool = False
    counter_matches: bool = False
    target_matches: bool = False
    evidence_ref: str = field(default='', repr=False)
    ad_attributed: bool | None = None


@dataclass(frozen=True)
class RecoveryEvidence:
    upload_id: str
    event_matches: bool = False
    payload_matches: bool = False
    counter_matches: bool = False
    target_matches: bool = False
    evidence_ref: str = field(default='', repr=False)


def utc_now():
    return datetime.now(timezone.utc)
