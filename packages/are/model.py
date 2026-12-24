"""Immutable, synthetic-only contracts. References are symbolic, never raw IDs."""
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

State = Literal["KEY_ABSENT", "EMPTY", "PLACEHOLDER", "INVALID", "VALID", "PRESENT",
                "ACCESS_DENIED", "UNOBSERVED", "ABSENT"]
Proof = Literal["VERIFIED", "PROVIDER", "UNVERIFIED"]
Relation = Literal["MATCH", "MISMATCH", "UNKNOWN"]
Flag = Literal["YES", "NO", "UNKNOWN"]
Route = Literal["NUMBERED", "PLAIN", "STATIC", "BOTH", "OTHER", "UNKNOWN"]
Axis = Literal["SOURCE", "MEDIUM", "CAMPAIGN", "CONTENT", "TERM"]
Stage = Literal["METRIKA", "ROISTAT", "PRIMARY", "DUPLICATE", "HTTP", "LEAD", "DEAL"]


@dataclass(frozen=True)
class Value:
    state: State = "UNOBSERVED"
    # A shared synthetic equality token is an explicit attestation in this adapter.
    token: str | None = None


@dataclass(frozen=True)
class Scope:
    portal: str
    project: str
    namespace: str
    cohort: str


@dataclass(frozen=True)
class Coverage:
    start: datetime
    until: datetime
    roster: bool = False
    orders: bool = False
    mail: bool = False
    proxies: bool = False
    visits: bool = False
    main: bool = False
    control: bool = False
    gaps: tuple[tuple[datetime, datetime], ...] = ()
    # Optional separate interval when the lead roster is shorter than visit history.
    roster_window: tuple[datetime, datetime] | None = None


@dataclass(frozen=True)
class Manifest:
    scope: Scope
    generation: str
    coverage: Coverage
    t0: datetime
    status: Literal["OBSERVED", "RUNNING", "FAILED", "INCOMPLETE_LOGS"] = "OBSERVED"
    schema: Literal["are-1"] = "are-1"
    policy: Literal["1.0"] = "1.0"
    sealed: bool = True
    stable: bool = True
    synthetic: bool = True


@dataclass(frozen=True)
class Lead:
    cid: Value
    channel: Literal["EMAIL", "OTHER"] = "EMAIL"
    product: str | None = None


@dataclass(frozen=True)
class Order:
    link: Relation


@dataclass(frozen=True)
class Mail:
    order: str
    original: str | None
    route: Route
    visit: str | None = None
    first: bool = True


@dataclass(frozen=True)
class Proxy:
    order: str
    role: Literal["PRIMARY", "DUPLICATE"]
    cid: Value
    visit: str | None = None
    number_match: Relation = "UNKNOWN"


@dataclass(frozen=True)
class Visit:
    cid: Value
    channel: Literal["DIRECT", "ORGANIC", "OTHER", "UNKNOWN"] = "UNKNOWN"


@dataclass(frozen=True)
class Touch:
    counter: Literal["MAIN", "CONTROL"]
    cid: Value
    channel: Literal["DIRECT", "ORGANIC", "INTERNAL", "OTHER", "UNKNOWN"]
    campaign: str | None = None


@dataclass(frozen=True)
class Campaign:
    owned: Flag
    linked_main: Flag


@dataclass(frozen=True)
class Qualification:
    # Summary of a verified business review, not a claim derived from a CID.
    stage: Literal["CONVERTED", "JUNK", "REVOKED", "UNKNOWN"]
    historical: bool = False
    direction: Flag = "UNKNOWN"
    recipient: Flag = "UNKNOWN"
    manager: Flag = "UNKNOWN"
    entries: int = 0
    no_exit: Flag = "UNKNOWN"
    history_complete: bool = False
    deal_link: Relation = "UNKNOWN"
    deal_access: State = "UNOBSERVED"
    deal_at: datetime | None = None
    deals: int = 0
    links_complete: bool = False
    unique: Flag = "UNKNOWN"


@dataclass(frozen=True)
class Need:
    key: str
    confirmed: bool


@dataclass(frozen=True)
class Integration:
    two_scenarios: Flag = "UNKNOWN"
    sent: Flag = "UNKNOWN"
    received: Flag = "UNKNOWN"
    applied: Flag = "UNKNOWN"


@dataclass(frozen=True)
class Comparison:
    axis: Axis
    left: Stage
    right: Stage
    left_state: State
    right_state: State
    equal: Relation
    same_touch: bool


Payload = Lead | Order | Mail | Proxy | Visit | Touch | Campaign | Qualification | Need | Integration | Comparison


@dataclass(frozen=True)
class Fact:
    lead: str
    source: str
    ref: str
    generation: str
    scope: Scope
    event_at: datetime
    known_at: datetime
    data: Payload
    version: int = 1
    quality: Proof = "VERIFIED"


@dataclass(frozen=True)
class Batch:
    manifest: Manifest
    facts: tuple[Fact, ...]
    checksum: str


@dataclass(frozen=True)
class FieldResult:
    ref: str
    axis: Axis
    left: Stage
    right: Stage
    left_state: State
    right_state: State
    result: Relation


@dataclass(frozen=True)
class Attribution:
    direct: str
    owned: str
    strict: str
    preceding: tuple[str, ...]
    paid: tuple[str, ...]
    owned_touches: tuple[str, ...]
    last_pre: tuple[str, ...]
    excluded: tuple[str, ...]
    provisional: tuple[str, ...]
    complete: bool


@dataclass(frozen=True)
class Decision:
    lead: str
    created: datetime
    cutoff: datetime | None
    period: str
    crm_state: State
    cid_decision: str
    cid_quality: str
    usable: bool
    linked_visits: tuple[str, ...]
    visit_channels: tuple[str, ...]
    attribution: Attribution
    qualification: str
    historical: bool
    need: str | None
    registrations: int
    originals: int | None
    duplicates: int
    confirmed_duplicates: int
    route: Route
    linked: Flag
    integration: Integration
    fields: tuple[FieldResult, ...]
    evidence: tuple[tuple[str, str, int, Proof], ...]
    rules: tuple[str, ...]
    reasons: tuple[str, ...]
    limitations: tuple[str, ...]
    conflicts: tuple[str, ...]
    fingerprint: str
    ready_to_send: bool = field(default=False, init=False)


@dataclass(frozen=True)
class Origin:
    scope: Scope
    generation: str
    schema: str
    policy: str
    checksum: str
    as_of: datetime


@dataclass(frozen=True)
class Missing:
    lead: str
    state: str
    origin: Origin
    prior: Decision
    qualification: Literal["UNKNOWN"] = field(default="UNKNOWN", init=False)
    stale: bool = field(default=True, init=False)
    ready_to_send: bool = field(default=False, init=False)

    @property
    def last_seen(self) -> datetime:
        return self.origin.as_of


@dataclass(frozen=True)
class ConflictEvidence:
    """Most recent observed conflict per lead, separate from current conclusions."""
    origin: Origin
    decision: Decision
    ready_to_send: bool = field(default=False, init=False)


@dataclass(frozen=True)
class Snapshot:
    """Accepted analytical content. No back pointer to a Result or another snapshot."""
    origin: Origin
    status: Literal["COMPLETE", "PARTIAL"]
    decisions: tuple[Decision, ...]
    missing: tuple[Missing, ...]
    rules: tuple[str, ...]
    reasons: tuple[str, ...]
    confirmed_needs: tuple[str, ...]
    unresolved: tuple[str, ...]
    ready_to_send: bool = field(default=False, init=False)


@dataclass(frozen=True)
class Result:
    status: str
    as_of: datetime
    scope: Scope | None
    decisions: tuple[Decision, ...]
    missing: tuple[Missing, ...]
    rules: tuple[str, ...]
    reasons: tuple[str, ...]
    confirmed_needs: tuple[str, ...] = ()
    unresolved: tuple[str, ...] = ()
    reevaluated: tuple[str, ...] = field(default=(), compare=False)
    # Analytical equality survives a relabelled generation. Compare origins explicitly
    # when auditing provenance, rather than using result equality as a cache key.
    last_good_state: Snapshot | None = field(default=None, compare=False)
    latest_observation: Snapshot | None = field(default=None, compare=False)
    last_conflicts: tuple[ConflictEvidence, ...] = ()
    requested_as_of: datetime | None = None
    ready_to_send: bool = field(default=False, init=False)

    @property
    def last_good(self) -> datetime | None:
        return self.last_good_state.origin.as_of if self.last_good_state else None

    @property
    def last_good_stale(self) -> bool:
        return self.last_good_state is not None and self.status != "COMPLETE"

    @property
    def observation_stale(self) -> bool:
        return self.latest_observation is not None and self.status not in ("COMPLETE", "PARTIAL")

    @property
    def qualified_needs(self) -> tuple[str, ...]:
        """Never count a need twice, or include an unresolved or revoked lead."""
        return tuple(sorted({d.need for d in self.decisions
                             if d.need and d.qualification == "RECHECKED"}))
