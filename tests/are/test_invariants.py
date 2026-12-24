"""Additional invariants beyond the numbered design examples."""
import ast
from copy import deepcopy
from dataclasses import FrozenInstanceError, replace
from pathlib import Path

import pytest

from packages.are import compare, evaluate, route_count, synthetic
from packages.are.model import Integration, Lead, Mail, Need, Order, Proxy, Qualification, Touch, Value
from test_core import (A, B, CREATED, DAY, EMPTY, FULL, MAIL, META, NOW, REVIEW, SCOPE, SEC,
                       cohort, edit, example, fact, omit, pair, run, single)


def test_X01_business_and_strict_intersections(check):
    # Build both metrics from decisions, rather than assigning sets to the engine.
    rows = []
    for name in "abcdefg":
        facts = example(crm=EMPTY if name == "e" else A, stage=REVIEW if name in "abcfg" else None)
        if name in "fg":
            facts += (fact("sx-second", Touch("MAIN", A, "INTERNAL"), MAIL - DAY),)
        if name in "de":
            facts = edit(facts, "sx-review", data=Qualification("UNKNOWN", historical=True))
        for f in facts:
            data = f.data
            if isinstance(data, Mail):
                data = replace(data, order=data.order + name,
                               visit=data.visit + name if data.visit else None,
                               original=data.original + name)
            if isinstance(data, Proxy):
                data = replace(data, order=data.order + name, visit=data.visit + name if data.visit else None)
            if isinstance(data, Touch) and data.campaign:
                data = replace(data, campaign=data.campaign + name)
            rows.append(replace(f, lead="sx-" + name, ref=f.ref + name, data=data))
    r = run(tuple(rows))
    check(r, "C09 A07 Q02 Q03", "VERIFIED_DUPLICATE_CHAIN")
    strict = {d.lead for d in r.decisions if d.attribution.strict == "YES"}
    own = {d.lead for d in r.decisions if d.attribution.owned == "CONFIRMED" and d.qualification == "RECHECKED"}
    original = {d.lead for d in r.decisions if d.crm_state == "VALID"}
    for keys, size in ((strict, 4), (own, 5)):
        delta = compare(replace(cohort(""), keys=frozenset(original & keys)),
                        replace(cohort(""), keys=frozenset(keys)))
        check(delta, "D01", "SAME_SCOPE_AND_WINDOW")
        assert (delta.before, delta.after, delta.net) == (size, 5, 5 - size)
    assert len(strict & own) == 3 and len(strict | own) == 7


def test_X02_immutability(check):
    batch = synthetic(META, example())
    before = deepcopy(batch)
    result = evaluate(batch, as_of=NOW)
    check(result, "C09", "VERIFIED_DUPLICATE_CHAIN")
    with pytest.raises(FrozenInstanceError):
        result.decisions[0].ready_to_send = True
    assert batch == before and evaluate(batch, as_of=NOW) == result
    with pytest.raises(TypeError):
        evaluate(batch)
    with pytest.raises(ValueError, match="TIME_REVIEW"):
        evaluate(batch, as_of=NOW.replace(tzinfo=None))


def test_X03_closed_dependency_graph(check):
    allowed = {"calendar", "csv", "collections", "dataclasses", "datetime", "hashlib",
               "io", "re", "typing", "types"}
    package = Path(__file__).parents[2] / "packages" / "are"
    for file in package.glob("*.py"):
        tree = ast.parse(file.read_text(encoding="utf8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert all(a.name in allowed for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                assert node.module in ({"model", "engine", "rules", "snapshot"} if node.level else allowed)
            elif isinstance(node, ast.Call):
                if isinstance(node.func, ast.Name):
                    assert node.func.id not in {"open", "eval", "exec", "__import__", "compile"}
                if isinstance(node.func, ast.Attribute):
                    assert node.func.attr not in {"now", "utcnow", "today", "timestamp", "connect"}
    check(run(example()), "S01", "ANALYSIS_ONLY")


def test_X04_followup_only_link(check):
    a = edit(example(), "sx-dynamic",
             data=Mail("sx-order", "sx-another", "BOTH", "sx-visit", first=False))
    d = single(a)
    check(d, "C10", "UNPROVEN_EQUALITY_OR_DUPLICATE")
    assert d.originals == 2 and d.cid_decision == "REVIEW" and not d.usable


def test_X05_foreign_order(check):
    d = single(edit(example(), "sx-order", data=Order("MISMATCH")))
    check(d, "C01", "CONFLICT_REQUIRES_REVIEW")
    assert not d.usable and d.duplicates == 1 and d.confirmed_duplicates == 0


def test_X06_unverified_source(check):
    d = single(edit(example(), "sx-repeat", quality="UNVERIFIED"))
    check(d, "C07", "REQUIRED_FACTS_INCOMPLETE")
    assert "UNVERIFIED_FACT" in d.limitations and not d.usable


def test_X07_no_hit_for_key(check):
    d = single(edit(example(), "sx-touch", data=Touch("MAIN", B, "DIRECT", "sx-campaign")))
    check(d, "C10", "UNPROVEN_EQUALITY_OR_DUPLICATE")
    assert d.cid_decision == "REVIEW" and not d.attribution.paid


def test_X08_explicit_requalification(check):
    rows = example(stage=REVIEW) + (fact("sx-review", Qualification("REVOKED"), CREATED + DAY, version=2),)
    prior = run(rows)
    d = single(rows + (fact("sx-review", REVIEW, CREATED + 2 * DAY, version=3),), previous=prior)
    check(prior, "Q01 G05", "REVOKED")
    check(d, "Q02", "BUSINESS_RECHECKED")
    assert prior.decisions[0].historical and d.historical and d.qualification == "RECHECKED"


def test_X09_closed_deal(check):
    d = single(example(stage=replace(REVIEW, historical=True, deal_access="ACCESS_DENIED")))
    check(d, "Q03", "PRIOR_ONLY")
    assert "DEAL_ACCESS_DENIED" in d.limitations and d.attribution.strict == "YES"


@pytest.mark.parametrize("field", ["orders", "proxies", "visits", "mail", "main"])
def test_X10_missing_required_source(check, field):
    d = single(example(), meta=replace(META, coverage=replace(FULL, **{field: False})))
    check(d, "C07", "REQUIRED_FACTS_INCOMPLETE" if field != "main" else "INSUFFICIENT_LOGS")
    assert not d.usable


def test_X11_missing_control_only(check):
    d = single(example(), meta=replace(META, coverage=replace(FULL, control=False)))
    check(d, "C09 A08", "STRICT_UNVERIFIABLE")
    assert d.usable and d.attribution.owned == "CONFIRMED" and d.attribution.strict == "UNKNOWN"


def test_X12_differing_scope(check):
    old = cohort("ab")
    changed = replace(old, scope=replace(SCOPE, namespace="sx-new"))
    d = compare(old, changed)
    check(d, "D02", "DIFFERENT_SCOPE")
    assert d.before is None and d.after is None and d.added is None


def test_X13_deny_unspecified_input(check):
    r = run((fact("sx-lead", Lead(Value("VALID", "untyped"))),))
    check(r, "G01", "SCHEMA_VIOLATION")
    assert not r.decisions
    r = run(example(), meta=replace(META, synthetic=False))
    check(r, "G01", "SCHEMA_VIOLATION")
    assert r.status == "REJECT_SNAPSHOT"


def test_X14_unproven_http(check):
    d = single(example() + (fact("sx-proof", Integration("YES", "YES"), quality="PROVIDER"),))
    check(d, "I01 I02", "DELIVERY_STEPS_UNPROVEN")
    assert d.integration.sent == d.integration.received == d.integration.applied == "UNKNOWN"


def test_X15_strict_when_no_ad_and_complete(check):
    a = edit(example(A), "sx-touch", data=Touch("MAIN", A, "ORGANIC"))
    d = single(a)
    check(d, "A04 A07 C04", "NO_DIRECT_IN_SCOPE")
    assert d.attribution.direct == "NONE_OBSERVED" and d.attribution.strict == "NO"


def test_X16_unobserved_source_yields_unknown(check):
    d = single(omit(example(), "sx-repeat", "sx-visit"))
    check(d, "C07", "REQUIRED_FACTS_INCOMPLETE")
    assert d.attribution.direct == "UNKNOWN" and not d.usable


def test_X17_qualified_needs_are_distinct(check):
    rows = pair() + tuple(fact("sx-need-" + name, Need("sx-shared", True), lead="sx-" + name)
                          for name in ("one", "two"))
    reviews = tuple(fact("sx-review-" + name, REVIEW, CREATED + 10 * SEC, lead="sx-" + name)
                    for name in ("one", "two"))
    confirmed = run(rows + reviews)
    check(confirmed, "N01 Q02", "CONFIRMED_NEED")
    assert len(confirmed.decisions) == 2 and confirmed.qualified_needs == ("sx-shared",)
    revoked = run(rows + tuple(replace(f, data=Qualification("REVOKED")) for f in reviews))
    check(revoked, "Q01", "REVOKED")
    assert revoked.qualified_needs == () and revoked.confirmed_needs == ("sx-shared",)


def test_X18_unknown_ratio_and_incomplete_coverage(check):
    r = run(example())
    empty = route_count(r, "PLAIN")
    check(empty, "D01", "DISTINCT_LEADS")
    assert empty.share_status == "UNKNOWN" and empty.missing_share is None


def test_X19_newer_revision_cannot_arrive_before_previous_version(check):
    a = edit(example(), "sx-lead", known_at=NOW)
    d = single(a + (fact("sx-lead", Lead(A), known=CREATED + DAY, version=2),))
    check(d, "C01", "CONFLICT_REQUIRES_REVIEW")
    assert "REVISION_ORDER_CONFLICT" in d.conflicts
    assert d.qualification == "UNKNOWN" and not d.usable


def test_X20_visible_again_after_interrupted_generation(check):
    old = run(example(), now=NOW - DAY)
    interrupted = run((), previous=old, meta=replace(META, stable=False))
    check(interrupted, "G02", "UNFINISHED_GENERATION")
    new = run((), previous=interrupted)
    check(new, "G06", "NOT_OBSERVED_CURRENT")
    assert new.missing[0].last_seen == old.as_of
    assert run(example(), previous=new).decisions == old.decisions


def test_X21_no_snapshot_replay_from_future(check):
    rejected = run(example(), previous=run(example()), now=NOW - SEC)
    check(rejected, "G01", "INCOMPATIBLE_PREVIOUS")
    assert rejected.status == "REJECT_SNAPSHOT" and not rejected.decisions


def test_X22_identical_label_does_not_authorize_another_source(check):
    denied = run(edit(example(), "sx-touch", source="sx-roistat"))
    check(denied, "G01", "INVALID_PROVENANCE")
    assert denied.status == "REJECT_SNAPSHOT"


def test_X23_coverage_lag_without_status_flag(check):
    old = run(example(), now=NOW - DAY)
    meta = replace(META, coverage=replace(FULL, until=MAIL - SEC))
    r = run(example(), meta=meta, previous=old)
    check(r, "G03 C07 A08", "WAIT_LOGS")
    assert r.status == "PARTIAL" and r.last_good == old.as_of
    assert not r.decisions[0].usable and r.decisions[0].attribution.strict == "UNKNOWN"


def test_X24_multiple_visits_cannot_authorize_order_only(check):
    a = example(Value("ACCESS_DENIED"))
    other = next(x for x in a if x.ref == "sx-visit")
    d = single(a + (replace(other, ref="sx-other"),
                    fact("sx-extra", Mail("sx-order", "sx-letter", "BOTH", "sx-other"), MAIL)))
    check(d, "C03", "ORDER_UNPROVEN")
    assert d.cid_decision == "INCOMPLETE" and not d.usable and not d.attribution.paid


def test_X25_visit_in_same_second_as_registration(check):
    d = single(edit(example(), "sx-visit", event_at=MAIL, known_at=MAIL))
    check(d, "C10 A01", "AMBIGUOUS_TIME")
    assert not d.usable and d.cid_decision == "REVIEW" and d.attribution.strict == "UNKNOWN"


def test_X26_relabelled_generation_does_not_change_decision(check):
    a = example()
    old = run(a)
    meta = replace(META, generation="sx-new")
    r = run(tuple(replace(f, generation=meta.generation) for f in reversed(a)),
            meta=meta, previous=old)
    check(r, "C09", "VERIFIED_DUPLICATE_CHAIN")
    assert r == old and not r.reevaluated


def test_X27_an_unresolved_link_is_not_a_negative(check):
    a = omit(example(), "sx-dynamic")
    r = run(a)
    check(r, "C10", "MISSING_MAIL_RELATION")
    route = route_count(r, "BOTH")
    check(route, "D01", "DISTINCT_LEADS")
    assert route.unknown == 1 and route.missing_share is None
