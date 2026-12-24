"""R1 state transitions using the original ARE synthetic fixture contract."""
from copy import deepcopy
from dataclasses import FrozenInstanceError, fields, is_dataclass, replace

import pytest

from packages.are import evaluate, summary_csv, synthetic
from packages.are.model import Result
from test_core import B, META, NOW, REVIEW, SCOPE, SEC, example, run


def corrupt(old, now=NOW, meta=META):
    batch = replace(synthetic(meta, example()), checksum="broken")
    return evaluate(batch, as_of=now, previous=old)


def test_RV01_reject_then_failure(check):
    old = run(example())
    bad = corrupt(old)
    failed = run((), meta=replace(META, status="FAILED"), previous=bad)
    empty = run((), previous=bad)
    check(bad, "G01", "DIGEST_MISMATCH")
    check(failed, "G02", "UNFINISHED_GENERATION")
    assert old.status == "COMPLETE" and len(old.decisions) == 1
    assert bad.status == "REJECT_SNAPSHOT" and not bad.decisions
    assert failed.status == "HOLD_LAST_GOOD" and not failed.decisions
    assert failed.last_good == old.as_of
    assert len(failed.missing) == 1, "G01 discarded the successful decision before G02"
    assert failed.missing[0].prior == old.decisions[0]
    assert empty.missing[0].state == "NOT_OBSERVED_CURRENT"
    fresh(check, old)
    rejected(check, bad, old, NOW)
    held(check, failed, old, NOW)
    absent(check, empty, old, NOW)
    assert not failed.last_conflicts


def test_RV02_partial_then_failure(check):
    old = run(example())
    partial = run(example(B), previous=old, meta=replace(META, status="INCOMPLETE_LOGS"),
                  now=NOW + SEC)
    failed = run((), previous=partial, meta=replace(META, status="FAILED"), now=NOW + 2 * SEC)
    check(old, "C09", "VERIFIED_DUPLICATE_CHAIN")
    check(partial, "G03 C01", "CONFLICT_REQUIRES_REVIEW")
    check(failed, "G02", "UNFINISHED_GENERATION")
    assert old.status == "COMPLETE" and old.decisions[0].cid_decision == "RECOVERED_ANALYTICS"
    assert partial.status == "PARTIAL" and partial.decisions[0].cid_decision == "CONFLICT"
    assert failed.status == "HOLD_LAST_GOOD" and not failed.decisions
    assert failed.last_good == old.as_of
    prior = failed.missing[0]
    assert (prior.prior.cid_decision, prior.last_seen) == ("RECOVERED_ANALYTICS", old.as_of)
    fresh(check, old)
    observed(check, partial, old, "sx-generation", NOW + SEC)
    held(check, failed, partial, NOW + 2 * SEC)
    conflict(failed, partial)
    assert failed.last_good_state.origin.checksum != failed.latest_observation.origin.checksum


def generation(previous, label, when, rows=(), status="OBSERVED", broken=False, scope=SCOPE):
    meta = replace(META, generation=label, status=status, scope=scope)
    batch = synthetic(meta, tuple(replace(row, generation=label, scope=scope) for row in rows))
    if broken:
        batch = replace(batch, checksum="broken")
    return evaluate(batch, previous=previous, as_of=when)


def fresh(check, r, label="sx-generation", when=NOW):
    check(r, "C09 Q03", "VERIFIED_DUPLICATE_CHAIN")
    assert r.status == "COMPLETE" and r.as_of == r.requested_as_of == r.last_good == when
    assert not r.last_good_stale and not r.observation_stale
    assert len(r.decisions) == 1 and not r.missing
    assert r.decisions[0].cid_decision == "RECOVERED_ANALYTICS"
    assert r.decisions[0].qualification == "HISTORICAL_ONLY" and not r.decisions[0].conflicts
    assert r.latest_observation is r.last_good_state
    accepted(r, label)


def accepted(r, label):
    snap = r.latest_observation
    assert snap.status == r.status and snap.ready_to_send is False
    assert snap.origin.scope == r.scope == SCOPE
    assert snap.origin.generation == label and snap.origin.as_of == r.as_of
    assert snap.origin.schema == META.schema and snap.origin.policy == META.policy
    assert len(snap.origin.checksum) == 64
    assert (snap.decisions, snap.missing, snap.reasons, snap.rules) == (
        r.decisions, r.missing, r.reasons, r.rules)
    assert (snap.confirmed_needs, snap.unresolved) == (r.confirmed_needs, r.unresolved)
    assert all(m.origin.scope == SCOPE and m.stale and not m.ready_to_send for m in r.missing)


def observed(check, r, good, label, when):
    check(r, "G03", "WAIT_LOGS")
    assert r.status == "PARTIAL" and r.as_of == r.requested_as_of == when
    assert r.last_good_state is (good.last_good_state if good else None)
    assert r.last_good == (good.as_of if good else None)
    assert r.last_good_stale == bool(good) and not r.observation_stale
    assert not r.missing and len(r.decisions) == 1
    accepted(r, label)


def conflict(r, partial):
    assert len(r.last_conflicts) == 1
    evidence = r.last_conflicts[0]
    assert evidence.origin == partial.latest_observation.origin
    assert evidence.origin.scope == SCOPE and evidence.origin.as_of == partial.as_of
    assert evidence.decision == partial.decisions[0]
    assert evidence.decision.cid_decision == "CONFLICT"
    assert "COMPETING_IDENTIFIERS" in evidence.decision.conflicts
    assert "CONFLICT_REQUIRES_REVIEW" in evidence.decision.reasons
    assert not evidence.ready_to_send and not evidence.decision.ready_to_send


def retained(r, prior, when):
    assert r.scope == prior.scope == SCOPE and r.requested_as_of == r.as_of == when
    assert not r.decisions and not r.qualified_needs and not r.confirmed_needs
    assert not {"G06", "G07"}.intersection(r.rules)
    assert r.last_good_state is prior.last_good_state
    assert r.latest_observation is prior.latest_observation and r.observation_stale
    assert r.last_good == prior.last_good and r.last_conflicts == prior.last_conflicts
    assert all(m.state == "UNKNOWN" and m.stale and m.qualification == "UNKNOWN"
               and not m.ready_to_send and not m.prior.ready_to_send for m in r.missing)
    good = r.last_good_state
    if good is None:
        assert not r.missing and not r.last_good_stale
    else:
        assert good.status == "COMPLETE" and good.origin.as_of == r.last_good
        assert r.last_good_stale and good.origin.scope == SCOPE and not good.ready_to_send
        expected = {d.lead: (good.origin, d) for d in good.decisions}
        expected.update({m.lead: (m.origin, m.prior) for m in good.missing})
        assert {m.lead: (m.origin, m.prior) for m in r.missing} == expected
        assert all(m.last_seen == m.origin.as_of <= r.last_good for m in r.missing)
    with pytest.raises(ValueError, match="NO_PUBLISHABLE_SNAPSHOT"):
        summary_csv(r)


def rejected(check, r, prior, when):
    check(r, "G01", "DIGEST_MISMATCH")
    assert r.status == "REJECT_SNAPSHOT"
    retained(r, prior, when)


def held(check, r, prior, when):
    check(r, "G02", "UNFINISHED_GENERATION")
    assert r.status == "HOLD_LAST_GOOD"
    retained(r, prior, when)


def absent(check, r, seen, when, label="sx-generation"):
    check(r, "G06", "NOT_OBSERVED_CURRENT")
    assert r.status == "COMPLETE" and r.last_good == r.as_of == when
    assert not r.decisions and len(r.missing) == 1
    assert r.missing[0].state == "NOT_OBSERVED_CURRENT"
    assert r.missing[0].origin == seen.latest_observation.origin
    assert r.missing[0].prior == seen.decisions[0]
    assert r.last_good_state is r.latest_observation and not r.last_good_stale
    accepted(r, label)


def test_RV03_repeated_interruption(check):
    old = run(example())
    fresh(check, old)
    prior = old
    for i, status in enumerate(("RUNNING", "FAILED", "RUNNING"), 1):
        when = NOW + i * SEC
        prior = generation(prior, "sx-busy", when, status=status)
        held(check, prior, old, when)
        assert "SOURCE_" + status in prior.reasons
        assert not prior.last_conflicts


def test_RV04_return_after_corruption(check):
    old = run(example())
    fresh(check, old)
    bad = generation(old, "sx-bad", NOW + SEC, example(B), broken=True)
    rejected(check, bad, old, NOW + SEC)
    new = generation(bad, "sx-return", NOW + 2 * SEC, example())
    fresh(check, new, "sx-return", NOW + 2 * SEC)
    assert new.decisions == old.decisions and not new.last_conflicts
    assert new.reevaluated == () and old.last_good_state.origin.generation == META.generation


def test_RV05_absent_only_on_complete(check):
    old = run(example())
    fresh(check, old)
    bad = corrupt(old, NOW + SEC)
    rejected(check, bad, old, NOW + SEC)
    new = generation(bad, "sx-empty", NOW + 2 * SEC)
    absent(check, new, old, NOW + 2 * SEC, "sx-empty")
    assert not new.last_conflicts


def test_RV06_partial_without_success(check):
    part = generation(None, "sx-partial", NOW, example(B), "INCOMPLETE_LOGS")
    observed(check, part, None, "sx-partial", NOW)
    check(part, "C01", "CONFLICT_REQUIRES_REVIEW")
    failed = generation(part, "sx-failed", NOW + SEC, status="FAILED")
    held(check, failed, part, NOW + SEC)
    assert failed.last_good is None and not failed.missing
    conflict(failed, part)


def test_RV07_clean_replay_retains_conflict_evidence(check):
    old = run(example())
    fresh(check, old)
    part = generation(old, "sx-dispute", NOW + SEC, example(B), "INCOMPLETE_LOGS")
    observed(check, part, old, "sx-dispute", NOW + SEC)
    check(part, "C01", "CONFLICT_REQUIRES_REVIEW")
    failed = generation(part, "sx-failed", NOW + 2 * SEC, status="FAILED")
    held(check, failed, part, NOW + 2 * SEC)
    conflict(failed, part)
    # Replay the original bytes, keeping the later dispute as independent evidence.
    new = run(example(), now=NOW + 3 * SEC, previous=failed)
    fresh(check, new, META.generation, NOW + 3 * SEC)
    assert new.reevaluated == ("sx-one",)
    conflict(new, part)
    assert not old.last_conflicts


def test_RV08_damaged_foreign_scope(check):
    old = run(example())
    baseline = deepcopy(old)
    fresh(check, old)
    foreign = replace(SCOPE, namespace="sx-foreign")
    bad = generation(old, "sx-foreign", NOW + SEC, example(B), broken=True, scope=foreign)
    check(bad, "G01", "DIGEST_MISMATCH")
    assert bad.status == "REJECT_SNAPSHOT" and "INCOMPATIBLE_PREVIOUS" in bad.reasons
    assert bad.as_of == NOW + SEC and bad.scope is None and bad.last_good is None
    assert bad.latest_observation is bad.last_good_state is None
    assert not bad.decisions and not bad.missing and not bad.last_conflicts
    assert "G06" not in bad.rules and "G07" not in bad.rules
    assert old == baseline and old.last_good_state == baseline.last_good_state
    fresh(check, old)


def graph_shape(root):
    """Count reachable records and actual depth, including hidden links in containers."""
    depths = {}
    types = {}

    def depth(obj):
        if not (is_dataclass(obj) or isinstance(obj, (tuple, list, dict, set, frozenset))):
            return 0
        if id(obj) in depths:
            return depths[id(obj)]
        if isinstance(obj, Result):
            assert obj is root, "A prior Result is still reachable"
        if is_dataclass(obj):
            name = type(obj).__name__
            types[name] = types.get(name, 0) + 1
            values = (getattr(obj, f.name) for f in fields(obj))
        else:
            values = obj.values() if isinstance(obj, dict) else obj
        depths[id(obj)] = 1 + max(map(depth, values), default=0)
        return depths[id(obj)]

    return depth(root), len(depths), types


def test_RV09_thousand_failures(check):
    old = run(example())
    fresh(check, old)
    part = generation(old, "sx-partial", NOW + SEC, example(B), "INCOMPLETE_LOGS")
    observed(check, part, old, "sx-partial", NOW + SEC)
    prior = part
    for i in range(1000):
        when = NOW + (i + 2) * SEC
        prior = generation(prior, "sx-failed", when, status="FAILED")
        held(check, prior, part, when)
        conflict(prior, part)
        actual = graph_shape(prior)
        if i == 0:
            first = actual
        assert actual == first and actual[2]["Result"] == 1 and actual[2]["Snapshot"] == 2
    print("RV09_SHAPE", first, actual)


def test_RV10_no_clock_rollback(check):
    old = run(example())
    fresh(check, old)
    prior = old
    for when in (NOW - 2 * SEC, NOW - SEC):
        prior = run(example(B), previous=prior, now=when)
        check(prior, "G01", "INCOMPATIBLE_PREVIOUS")
        assert prior.status == "REJECT_SNAPSHOT" and prior.as_of == prior.last_good == NOW
        assert prior.requested_as_of == when and prior.scope == SCOPE
        assert prior.last_good_state is prior.latest_observation is old.last_good_state
        assert prior.observation_stale and prior.last_good_stale
        assert not prior.decisions and not prior.missing and not prior.last_conflicts
        assert {"G06", "G07"}.isdisjoint(prior.rules)
    held(check, generation(prior, "sx-failed", NOW + SEC, status="FAILED"), old, NOW + SEC)


def test_RV11_new_qualification_in_partial(check):
    old = run(example())
    fresh(check, old)
    part = generation(old, "sx-review", NOW + SEC, example(stage=REVIEW), "INCOMPLETE_LOGS")
    observed(check, part, old, "sx-review", NOW + SEC)
    check(part, "Q02", "BUSINESS_RECHECKED")
    assert part.decisions[0].qualification == "RECHECKED"
    failed = generation(part, "sx-failed", NOW + 2 * SEC, status="FAILED")
    held(check, failed, part, NOW + 2 * SEC)
    assert failed.missing[0].prior.qualification == "HISTORICAL_ONLY"
    assert failed.latest_observation.decisions[0].qualification == "RECHECKED"
    assert not failed.last_conflicts


def test_RV12_recovery_after_both_failure_modes(check):
    old = run(example())
    fresh(check, old)
    part = generation(old, "sx-partial", NOW + SEC, example(B), "INCOMPLETE_LOGS")
    observed(check, part, old, "sx-partial", NOW + SEC)
    check(part, "C01", "CONFLICT_REQUIRES_REVIEW")
    bad = generation(part, "sx-bad", NOW + 2 * SEC, example(), broken=True)
    rejected(check, bad, part, NOW + 2 * SEC)
    failed = generation(bad, "sx-busy", NOW + 3 * SEC, status="FAILED")
    held(check, failed, part, NOW + 3 * SEC)
    for state in (part, bad, failed):
        conflict(state, part)
    new = generation(failed, "sx-restored", NOW + 4 * SEC, example(B))
    accepted(new, "sx-restored")
    check(new, "C01", "CONFLICT_REQUIRES_REVIEW")
    assert new.status == "COMPLETE" and new.as_of == new.last_good == NOW + 4 * SEC
    assert new.last_good_state is new.latest_observation and not new.last_good_stale
    assert not new.missing and not new.decisions[0].usable
    conflict(new, new)
    conflict(failed, part)


def test_RX01_partial_only_then_absent(check):
    part = generation(None, "sx-part", NOW, example(B), "INCOMPLETE_LOGS")
    observed(check, part, None, "sx-part", NOW)
    failed = generation(part, "sx-failed", NOW + SEC, status="FAILED")
    held(check, failed, part, NOW + SEC)
    empty = generation(failed, "sx-empty", NOW + 2 * SEC)
    absent(check, empty, part, NOW + 2 * SEC, "sx-empty")
    conflict(empty, part)
    second_failure = generation(empty, "sx-failed", NOW + 3 * SEC, status="FAILED")
    held(check, second_failure, empty, NOW + 3 * SEC)
    assert second_failure.missing[0].last_seen == part.as_of
    assert second_failure.last_good == empty.as_of


def test_RX02_multiple_leads_no_mixing(check):
    second = replace(example()[0], lead="sx-two", ref="sx-other")
    old = run(example() + (second,))
    check(old, "C09", "VERIFIED_DUPLICATE_CHAIN")
    part = generation(old, "sx-part", NOW + SEC, example(B), "INCOMPLETE_LOGS")
    check(part, "G03 C01", "CONFLICT_REQUIRES_REVIEW")
    assert part.missing[0].lead == "sx-two" and part.missing[0].state == "UNKNOWN"
    assert part.missing[0].origin == old.latest_observation.origin
    failed = generation(part, "sx-busy", NOW + 2 * SEC, status="RUNNING")
    held(check, failed, part, NOW + 2 * SEC)
    assert len(failed.missing) == 2
    new = generation(failed, "sx-empty", NOW + 3 * SEC)
    check(new, "G06", "NOT_OBSERVED_CURRENT")
    assert [m.lead for m in new.missing] == ["sx-one", "sx-two"]
    assert [m.last_seen for m in new.missing] == [part.as_of, old.as_of]
    assert new.missing[0].prior.cid_decision == "CONFLICT"
    conflict(new, part)


def test_RX03_scope_on_unfinished_or_relabelled_input(check):
    old = run(example(B))
    check(old, "C01", "CONFLICT_REQUIRES_REVIEW")
    for field in ("project", "portal", "namespace", "cohort"):
        foreign = replace(SCOPE, **{field: "sx-other"})
        for prior in (old, replace(old, scope=foreign)):
            result = generation(prior, "sx-busy", NOW + SEC, status="FAILED", scope=foreign)
            check(result, "G01", "INCOMPATIBLE_PREVIOUS")
            assert "SOURCE_FAILED" in result.reasons
            assert result.status == "REJECT_SNAPSHOT" and result.scope is None
            assert result.last_good_state is result.latest_observation is None
            assert not result.missing and not result.last_conflicts
    assert old.scope == SCOPE and old.last_conflicts


def test_RX04_immutable_deterministic_replay(check):
    old = run(example())
    before = deepcopy(old)
    states = []
    for rows in (example(B), tuple(reversed(example(B)))):
        part = generation(old, "sx-part", NOW + SEC, rows, "INCOMPLETE_LOGS")
        bad = corrupt(part, NOW + 2 * SEC)
        failed = generation(bad, "sx-failed", NOW + 3 * SEC, status="FAILED")
        held(check, failed, part, NOW + 3 * SEC)
        conflict(failed, part)
        states.append((failed, failed.last_good_state, failed.latest_observation, failed.last_conflicts))
    assert states[0] == states[1] and old == before
    assert old.last_good_state == before.last_good_state
    for obj, attr in ((old.last_good_state, "decisions"), (old.latest_observation.origin, "as_of"),
                      (part.last_conflicts[0], "decision"), (failed.missing[0], "origin")):
        with pytest.raises(FrozenInstanceError):
            setattr(obj, attr, None)
    assert old.last_good_state == before.last_good_state


def test_RX05_same_instant_distinct_generations(check):
    old = run(example())
    fresh(check, old)
    part = generation(old, "sx-part", NOW, example(B), "INCOMPLETE_LOGS")
    observed(check, part, old, "sx-part", NOW)
    failed = generation(part, "sx-new", NOW, status="FAILED")
    held(check, failed, part, NOW)
    conflict(failed, part)
    assert failed.missing[0].origin.generation == META.generation
    assert failed.latest_observation.origin.generation == "sx-part"
    assert failed.last_good_stale and failed.observation_stale


def test_RX06_unstable_and_unsealed_publication(check):
    old = run(example())
    fresh(check, old)
    failed = run(example(B), previous=old, meta=replace(META, sealed=False, stable=False))
    held(check, failed, old, NOW)
    assert {"UNSTABLE", "UNSEALED"} <= set(failed.reasons)
    assert not failed.last_conflicts
    resumed = generation(failed, "sx-stable", NOW + SEC, example())
    fresh(check, resumed, "sx-stable", NOW + SEC)
    assert not resumed.last_conflicts
