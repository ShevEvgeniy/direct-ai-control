"""Public in-memory replay and cohort comparisons. No clock, I/O or delivery path."""
import csv
import io
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime

from .model import (Batch, ConflictEvidence, Lead, Manifest, Missing, Origin, Result,
                    Scope, Snapshot)
from .rules import decide
from .snapshot import aware, digest, gate, select, symbol, valid, year_shift


def _compatible(previous, batch):
    """Missing or foreign scope cannot authorize a carry-over, even on gate failure."""
    if previous is None:
        return True
    snapshots = (previous.last_good_state, previous.latest_observation)
    if previous.scope is None:
        return not (any(snapshots) or previous.last_conflicts)
    if (type(batch) is not Batch or type(batch.manifest) is not Manifest
            or not valid(batch.manifest.scope, Scope) or batch.manifest.scope != previous.scope):
        return False
    for state in snapshots:
        if state and (state.origin.scope != previous.scope
                      or any(m.origin.scope != previous.scope for m in state.missing)):
            return False
    return all(c.origin.scope == previous.scope for c in previous.last_conflicts)


def _reject(as_of, failure, previous, batch, incompatible):
    """Keep only accepted, same-scope snapshots. Never turn retained rows into decisions."""
    rule, reason = failure
    reasons = {reason, "ANALYSIS_ONLY"}
    if rule == "G02":
        if batch.manifest.status in ("RUNNING", "FAILED"):
            reasons.add("SOURCE_" + batch.manifest.status)
        if not batch.manifest.sealed:
            reasons.add("UNSEALED")
        if not batch.manifest.stable:
            reasons.add("UNSTABLE")
    if incompatible:
        reasons.add("INCOMPATIBLE_PREVIOUS")
        rule, previous = "G01", None
    effective = as_of
    if previous and as_of < previous.as_of:
        effective = previous.as_of
        rule = "G01"
        reasons.add("INCOMPATIBLE_PREVIOUS")
    good = previous.last_good_state if previous else None
    latest = previous.latest_observation if previous else None
    # Compatibility view for callers of missing. Never pair a partial decision
    # with a successful timestamp or infer a disappearance from a rejected input.
    stale = ()
    if good and as_of == effective:
        stale = tuple(Missing(d.lead, "UNKNOWN", good.origin, d) for d in good.decisions)
        stale += tuple(Missing(m.lead, "UNKNOWN", m.origin, m.prior) for m in good.missing)
    return Result("HOLD_LAST_GOOD" if rule == "G02" else "REJECT_SNAPSHOT", effective,
                  previous.scope if previous else None, (), stale, (rule, "S01"),
                  tuple(sorted(reasons)), last_good_state=good, latest_observation=latest,
                  last_conflicts=previous.last_conflicts if previous else (),
                  requested_as_of=as_of)


def evaluate(batch: Batch, *, as_of: datetime, previous: Result | None = None) -> Result:
    """Replay a full generation. Reuse accepted content only within the prior scope."""
    if not aware(as_of):
        raise ValueError("TIME_REVIEW")
    failure = gate(batch, as_of)
    # Check scope even on a broken checksum or an unfinished foreign generation.
    incompatible = not _compatible(previous, batch)
    if failure or incompatible or (previous and previous.as_of > as_of):
        return _reject(as_of, failure or ("G01", "INCOMPATIBLE_PREVIOUS"), previous,
                       batch, incompatible)
    manifest = batch.manifest
    groups, rules = select(batch.facts, as_of)
    rules.add("S01")
    reasons = {"ANALYSIS_ONLY"}
    if "G04" in rules:
        reasons.add("EXCLUDE_AS_OF")
    if "G05" in rules:
        reasons.add("DUPLICATES_OR_REVISIONS")
    if not manifest.coverage.roster:
        reasons.add("PARTIAL_ROSTER")
    partial = manifest.status == "INCOMPLETE_LOGS" or not manifest.coverage.roster
    if manifest.status == "INCOMPLETE_LOGS":
        rules.add("G03")
        reasons.add("WAIT_LOGS")
    latest = previous.latest_observation if previous else None
    old = {}
    if latest:
        old = {d.lead: (d, latest.origin) for d in latest.decisions}
        old.update({m.lead: (m.prior, m.origin) for m in latest.missing})
    decisions, missing, changed = [], [], []
    for key, group in sorted(groups.items()):
        leads = [f for f in group.facts if isinstance(f.data, Lead)]
        if not leads:
            reasons.add("MISSING_LEAD_FACT")
            partial = True
            continue
        # All time-dependent predicates enter this fingerprint, not the generation label.
        semantic = tuple((x.source, x.ref, x.version, x.quality, x.event_at, x.known_at, x.data)
                         for x in group.facts)
        fingerprint = digest(manifest.scope, manifest.t0, manifest.coverage, manifest.policy,
                             manifest.status, group.conflicts, group.uncertain, group.prior_reviews,
                             semantic, as_of < year_shift(min(x.event_at for x in leads), 1))
        prior = old.pop(key, (None, None))[0]
        if prior and prior.fingerprint == fingerprint:
            d = prior
        else:
            d = decide(key, group, manifest, as_of, fingerprint)
            changed.append(key)
        decisions.append(d)
        if "WAIT_LOGS" in d.limitations:
            # A known coverage lag overrides an optimistic generation label.
            partial = True
            rules.add("G03")
            reasons.add("WAIT_LOGS")
        rules.update(d.rules)
        reasons.update(d.reasons)
    c = manifest.coverage
    start, end = c.roster_window or (c.start, c.until)
    for key, (prior, last_origin) in sorted(old.items()):
        if partial or "G04" in rules:
            state = "UNKNOWN"
        elif not start <= prior.created < end:
            state = "OUT_OF_WINDOW"
            rules.add("G07")
        else:
            state = "NOT_OBSERVED_CURRENT"
            rules.add("G06")
        reasons.add(state)
        missing.append(Missing(key, state, last_origin, prior))
    origin = Origin(manifest.scope, manifest.generation, manifest.schema, manifest.policy,
                    batch.checksum, as_of)
    current = Snapshot(origin, "PARTIAL" if partial else "COMPLETE",
                       tuple(decisions), tuple(missing), tuple(sorted(rules)), tuple(sorted(reasons)),
                       tuple(sorted({d.need for d in decisions if d.need})),
                       tuple(d.lead for d in decisions if not d.need))
    good = previous.last_good_state if previous else None
    conflicts = {c.decision.lead: c for c in previous.last_conflicts} if previous else {}
    for d in decisions:
        if d.conflicts:
            conflicts[d.lead] = ConflictEvidence(origin, d)
    return Result(current.status, as_of, manifest.scope, current.decisions, current.missing,
                  current.rules, current.reasons, current.confirmed_needs, current.unresolved,
                  reevaluated=tuple(changed), last_good_state=good if partial else current,
                  latest_observation=current, requested_as_of=as_of,
                  last_conflicts=tuple(conflicts[k] for k in sorted(conflicts)))


@dataclass(frozen=True)
class Cohort:
    scope: Scope
    window: tuple[datetime, datetime]
    criterion: str
    as_of: datetime
    keys: frozenset[str]
    complete: bool = True


@dataclass(frozen=True)
class Delta:
    status: str
    rules: tuple[str, ...]
    reasons: tuple[str, ...]
    before: int | None = None
    after: int | None = None
    intersection: tuple[str, ...] | None = None
    union: tuple[str, ...] | None = None
    added: tuple[str, ...] | None = None
    dropped: tuple[str, ...] | None = None
    net: int | None = None
    ready_to_send: bool = field(default=False, init=False)


def compare(before: Cohort | None, after: Cohort | None) -> Delta:
    issues = set()
    for c in (before, after):
        if c is None:
            issues.add("MISSING_BASE")
        elif (not valid(c.scope, Scope) or not symbol(c.criterion) or type(c.keys) is not frozenset
              or not all(symbol(k) for k in c.keys) or not aware(c.as_of)
              or len(c.window) != 2 or not all(aware(t) for t in c.window)
              or not c.window[0] < c.window[1] <= c.as_of or c.complete is not True):
            issues.add("INCOMPLETE_COHORT")
    if before and after:
        for name in ("scope", "window", "criterion", "as_of"):
            if getattr(before, name) != getattr(after, name):
                issues.add("DIFFERENT_" + name.upper())
    if issues:
        return Delta("UNKNOWN", ("D02", "S01"), tuple(sorted(issues)))
    a, b = before.keys, after.keys
    return Delta("COMPARABLE", ("D01", "S01"), ("SAME_SCOPE_AND_WINDOW",), len(a), len(b),
                 tuple(sorted(a & b)), tuple(sorted(a | b)), tuple(sorted(b - a)),
                 tuple(sorted(a - b)), len(b) - len(a))


@dataclass(frozen=True)
class RouteCount:
    leads: int
    linked: int
    unlinked: int
    unknown: int
    conflict_count: int
    missing_share: float | None
    share_status: str
    rules: tuple[str, ...] = ("D01", "S01")
    reasons: tuple[str, ...] = ("DISTINCT_LEADS",)
    ready_to_send: bool = field(default=False, init=False)


def route_count(result: Result, route: str) -> RouteCount:
    selected = {d.lead: d for d in result.decisions if d.route == route}
    counts = Counter(d.linked for d in selected.values())
    total = counts["YES"] + counts["NO"]
    return RouteCount(len(selected), counts["YES"], counts["NO"], counts["UNKNOWN"],
                      sum(bool(d.conflicts) for d in selected.values()),
                      counts["NO"] / total if total else None, "KNOWN" if total else "UNKNOWN")


def summary_csv(result: Result) -> str:
    """Only anonymous aggregate dimensions. No arbitrary strings, evidence or lead references."""
    if result.status not in ("COMPLETE", "PARTIAL"):
        raise ValueError("NO_PUBLISHABLE_SNAPSHOT")
    values = Counter((d.cid_decision, d.qualification) for d in result.decisions)
    out = io.StringIO(newline="")
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(("cid_decision", "qualification", "lead_count", "ready_to_send"))
    for (cid, state), n in sorted(values.items()):
        if (cid not in {"KEEP_CRM", "CONFLICT", "RECOVERED_ANALYTICS", "NO_RECOVERY",
                        "REVIEW", "INCOMPLETE", "ORDER_ONLY"} or
                state not in {"RECHECKED", "HISTORICAL_ONLY", "REVOKED", "JUNK", "UNKNOWN"}):
            raise ValueError("UNSAFE_DIMENSION")
        writer.writerow((cid, state, n, "false"))
    return out.getvalue()
