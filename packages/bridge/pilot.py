"""Single-event authorization contract. It never releases production networking."""
from dataclasses import dataclass, field
from datetime import timedelta
import re

from .core import _digest, timestamp
from .delivery import COUNTER, GOAL_ID, TARGET, DeliveryError


@dataclass(frozen=True)
class PilotAuthorization:
    authorization_id: str
    journal_id: str
    event_key: str
    fingerprint: str
    t0: str
    not_before: str
    expires_at: str
    evidence_ref: str = field(repr=False)
    counter_id: str = COUNTER
    target: str = TARGET
    goal_id: str = GOAL_ID
    mode: str = 'SINGLE_EVENT_PILOT'
    max_post_attempts: int = 1

    def validate(self, policy, journal_id, now):
        try:
            start, end, t0 = map(timestamp, (self.not_before, self.expires_at, self.t0))
            valid = (self.mode == policy.mode == 'SINGLE_EVENT_PILOT'
                     and self.counter_id == policy.counter_id == COUNTER
                     and self.target == policy.target == TARGET and self.goal_id == GOAL_ID
                     and type(self.max_post_attempts) is int and self.max_post_attempts == 1
                     and self.journal_id == journal_id
                     and policy.t0_approved is True and t0 == timestamp(policy.t0)
                     and t0 <= start <= now < end and end - start <= timedelta(hours=24)
                     and all(isinstance(v, str) and re.fullmatch('[a-f0-9]{64}', v)
                             for v in (self.event_key, self.fingerprint))
                     and isinstance(self.authorization_id, str)
                     and re.fullmatch('[a-f0-9]{32}', self.authorization_id)
                     and isinstance(self.evidence_ref, str) and 1 <= len(self.evidence_ref) <= 256)
        except (ValueError, TypeError, AttributeError, OverflowError):
            valid = False
        if not valid:
            raise DeliveryError('PILOT_AUTHORIZATION_INVALID')

    def tag(self, secret):
        # The private approval reference is never persisted in plain text.
        return _digest(secret, 'pilot-authorization', self.authorization_id, self.journal_id,
                       self.event_key, self.fingerprint, self.t0, self.not_before,
                       self.expires_at, self.evidence_ref, self.counter_id,
                       self.target, self.goal_id, self.mode, self.max_post_attempts)


def pilot_event_proven(event):
    """Independent evidence required in addition to the five business gates.

    These flags are assertions from a reviewed candidate manifest, not derived
    from an empty ledger, a schedule match, a phone number or Target uniqueness.
    """
    evidence = event.get('pilot_evidence')
    return (isinstance(evidence, dict) and all(evidence.get(k) is True for k in (
        'canonical_need_reviewed', 'manager_actor_verified', 'direct_campaign_confirmed',
        'target_exclusive', 'business_event_exclusive', 'external_history_checked',
        'journal_continuity_confirmed', 'no_prior_or_uncertain_attempt'))
        and event.get('paid_origin_proven') is True)
