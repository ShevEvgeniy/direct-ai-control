"""Synthetic examples. Equality tokens never contain visitor identifiers."""
import builtins
import csv
import io
import os
import socket
import sqlite3
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from random import Random

import pytest

from packages.are import Cohort, compare, evaluate, route_count, summary_csv, synthetic
from packages.are.model import (
    Campaign, Comparison, Coverage, Fact, Integration, Lead, Mail, Manifest,
    Need, Order, Proxy, Qualification, Scope, Touch, Value, Visit,
)

UTC = timezone.utc
DAY = timedelta(days=1)
SEC = timedelta(seconds=1)
MAIL = datetime(2032, 2, 29, 11, tzinfo=UTC)
CREATED = MAIL + 5 * SEC
NOW = MAIL + 7 * DAY
T0 = CREATED - DAY
LEFT = datetime(2031, 2, 28, 11, tzinfo=UTC)
SCOPE = Scope("sx-portal", "sx-project", "sx-epoch", "sx-cohort")
FULL = Coverage(LEFT, NOW, True, True, True, True, True, True, True)
META = Manifest(SCOPE, "sx-generation", FULL, T0)
A = Value("VALID", "sx-alpha")
B = Value("VALID", "sx-beta")
BAD = Value("PLACEHOLDER")
EMPTY = Value("EMPTY")
REVIEW = Qualification("CONVERTED", False, "YES", "YES", "YES", 1, "YES", True,
                       "MATCH", "VALID", CREATED + SEC, 1, True, "YES")


def fact(ref, data, when=CREATED, *, known=None, version=1, quality="VERIFIED", lead="sx-one"):
    if isinstance(data, (Visit, Mail, Order, Proxy)):
        source = "sx-roistat"
    elif isinstance(data, (Lead, Qualification)):
        source = "sx-crm"
    elif isinstance(data, Need):
        source = "sx-review"
    elif isinstance(data, Touch):
        source = "sx-metrika"
    elif isinstance(data, Campaign):
        source = "sx-direct"
    else:
        source = "sx-proof"
    return Fact(lead, source, ref, META.generation, SCOPE, when, known or when, data, version, quality)


def example(crm=BAD, *, delay=6, key=A, stage=None):
    primary = MAIL + 4 * SEC
    return (
        fact("sx-lead", Lead(crm)),
        fact("sx-order", Order("MATCH"), primary),
        fact("sx-static", Mail("sx-order", "sx-letter", "BOTH"), MAIL),
        fact("sx-dynamic", Mail("sx-order", "sx-letter", "BOTH", "sx-visit"), MAIL),
        fact("sx-first", Proxy("sx-order", "PRIMARY", BAD), primary),
        fact("sx-repeat", Proxy("sx-order", "DUPLICATE", key, "sx-visit", "MATCH"),
             primary + delay * SEC),
        fact("sx-visit", Visit(key, "DIRECT"), MAIL - 80 * SEC),
        fact("sx-touch", Touch("MAIN", key, "DIRECT", "sx-campaign"), MAIL - 81 * SEC),
        fact("sx-campaign", Campaign("YES", "YES")),
        fact("sx-review", stage or Qualification("UNKNOWN", historical=True), CREATED + 180 * SEC),
    )


def omit(facts, *refs):
    return tuple(f for f in facts if f.ref not in refs)


def edit(facts, target, **changes):
    assert any(x.ref == target for x in facts)
    return tuple(replace(x, **changes) if x.ref == target else x for x in facts)


def run(facts, *, meta=META, now=NOW, previous=None):
    return evaluate(synthetic(meta, facts), as_of=now, previous=previous)


def single(facts, **options):
    r = run(facts, **options)
    assert len(r.decisions) == 1
    return r.decisions[0]


def cohort(keys):
    return Cohort(SCOPE, (LEFT, NOW), "sx-same-rule", NOW, frozenset("sx-" + k for k in keys))


def test_T01_recovery_already_accounted(check):
    d = single(example())
    check(d, "C09 A03 A05 A07 Q03", "VERIFIED_DUPLICATE_CHAIN")
    assert (d.crm_state, d.cid_decision, d.qualification) == (
        "PLACEHOLDER", "RECOVERED_ANALYTICS", "HISTORICAL_ONLY")
    assert d.usable and d.attribution.strict == "YES" and d.attribution.owned == "CONFIRMED"
    assert d.registrations == 2 and d.originals == d.duplicates == 1
    delta = compare(cohort("a"), cohort("a" if d.attribution.owned == "CONFIRMED" else ""))
    check(delta, "D01", "SAME_SCOPE_AND_WINDOW")
    assert delta.added == () and delta.net == 0


def test_T02_junk_is_advertised_but_not_qualified(check):
    d = single(example(delay=12, stage=Qualification("JUNK")))
    check(d, "C09 Q01 A05", "JUNK")
    assert d.usable and d.qualification == "JUNK" and d.attribution.owned == "CONFIRMED"


def test_T03_order_only_and_return(check):
    a = example(Value("ACCESS_DENIED"), delay=19, stage=Qualification("UNKNOWN"))
    a = edit(a, "sx-touch", event_at=MAIL - DAY)
    a = edit(a, "sx-visit", event_at=MAIL - DAY)
    d = single(a + (fact("sx-again", Touch("MAIN", A, "INTERNAL"), MAIL - SEC),
                    fact("sx-later", Touch("MAIN", A, "DIRECT", "sx-campaign"), MAIL + DAY)))
    check(d, "C02 Q04 A01 A03", "VERIFIED_ORDER_ONLY")
    assert d.cid_decision == "ORDER_ONLY" and not d.usable
    assert d.qualification == "UNKNOWN" and d.attribution.owned == "CONFIRMED"
    assert d.attribution.last_pre == ("sx-again",) and d.attribution.excluded == ("sx-later",)
    assert d.attribution.paid == ("sx-touch",) and len(d.attribution.preceding) == 2


def test_T04_organic_without_cid(check):
    a = edit(example(delay=7), "sx-visit", data=Visit(EMPTY, "ORGANIC"))
    a = edit(a, "sx-repeat", data=Proxy("sx-order", "DUPLICATE", BAD, "sx-visit", "MATCH"))
    d = single(omit(a, "sx-touch"))
    check(d, "C08 A04 Q03", "VISIT_WITHOUT_CID")
    assert d.cid_decision == "NO_RECOVERY" and d.visit_channels == ("ORGANIC",)
    assert d.attribution.direct == "UNKNOWN" and not d.usable


def test_T05_keep_conflicting_original(check):
    d = single(example(A, delay=31, key=B))
    check(d, "C01", "CONFLICT_REQUIRES_REVIEW")
    assert d.crm_state == "VALID" and d.cid_decision == "CONFLICT"
    assert "COMPETING_IDENTIFIERS" in d.conflicts and not d.attribution.owned_touches


def test_T06_other_visit_between_registrations(check):
    a = edit(example(A, delay=35, key=B), "sx-visit", event_at=MAIL + SEC, known_at=MAIL + SEC)
    a = edit(a, "sx-dynamic", event_at=MAIL + 2 * SEC, known_at=MAIL + 2 * SEC)
    d = single(a)
    check(d, "C01 A01", "CONFLICT_REQUIRES_REVIEW")
    assert d.cutoff == MAIL and "TIME_REVIEW" in d.limitations and not d.attribution.paid


def test_T07_duplicate_order_and_replay(check):
    a = example() * 2
    r = run(a)
    b = list(a)
    Random(17).shuffle(b)
    for order in (tuple(reversed(a)), tuple(b)):
        assert run(order) == r
    check(r, "G05 C09", "DUPLICATES_OR_REVISIONS")
    assert len(r.decisions) == 1 and r.decisions[0].duplicates == 1
    delta = compare(cohort("a"), cohort("aa"))
    check(delta, "D01", "SAME_SCOPE_AND_WINDOW")
    assert delta.net == 0


@pytest.mark.parametrize("seconds", [60667, 233467])
def test_T08_late_evidence(check, seconds):
    a = example(delay=seconds)
    before = run(a, now=MAIL + 10 * SEC)
    after = run(a, previous=before)
    check(before, "G04", "EXCLUDE_AS_OF")
    check(after, "C09", "VERIFIED_DUPLICATE_CHAIN")
    assert before.decisions[0].duplicates == 0 and not before.decisions[0].usable
    assert after.decisions[0].duplicates == 1 and after.decisions[0].usable


def test_T09_late_conflict(check):
    a = example() + (fact("sx-late", Proxy("sx-order", "DUPLICATE", B, "sx-visit", "MATCH"),
                          MAIL + DAY, known=MAIL + 4 * DAY),)
    prior = run(a, now=MAIL + 2 * DAY)
    current = run(a + (a[-1],), previous=prior)
    check(current, "C01 G05", "CONFLICT_REQUIRES_REVIEW")
    check(prior, "G04 C09", "EXCLUDE_AS_OF")
    assert prior.decisions[0].usable and len(current.decisions) == 1
    assert current.decisions[0].cid_decision == "CONFLICT"


def test_T10_no_negative_from_empty_fallback(check):
    prior = run(example(), now=NOW - DAY)
    r = run(omit(example(), "sx-touch"), meta=replace(META, status="INCOMPLETE_LOGS"), previous=prior)
    check(r, "G03 C07 A08", "WAIT_LOGS")
    d = r.decisions[0]
    assert d.cid_decision == "INCOMPLETE" and d.attribution.direct == "UNKNOWN"
    assert r.last_good == prior.as_of


def test_T11_valid_initial_with_and_without_logs(check):
    for state in ("OBSERVED", "INCOMPLETE_LOGS"):
        d = single(example(A), meta=replace(META, status=state))
        check(d, "C04", "PROTECT_CRM")
        assert d.cid_decision == "KEEP_CRM" and d.usable
        if state == "INCOMPLETE_LOGS":
            assert d.attribution.strict == "UNKNOWN"


@pytest.mark.parametrize("counter", ["MAIN", "CONTROL"])
def test_T12_two_visits(check, counter):
    d = single(example() + (fact("sx-alt", Touch(counter, A, "DIRECT", "sx-campaign"), MAIL - DAY),))
    check(d, "A03 A07", "NOT_UNIQUE_OWN_VISIT")
    assert d.attribution.strict == "NO" and d.attribution.owned == "CONFIRMED"
    assert len(d.attribution.preceding) == 2 and d.usable


@pytest.mark.parametrize("gap", [0, 1])
def test_T13_exclude_after_original(check, gap):
    t = MAIL + SEC * gap
    d = single(edit(example(A), "sx-touch", event_at=t, known_at=t))
    check(d, "A01", "EXCLUDED_NON_PRE")
    assert d.attribution.excluded == ("sx-touch",) and not d.attribution.paid
    assert ("AMBIGUOUS_TIME" in d.limitations) == (gap == 0)
    missing = single(edit(example(), "sx-touch", event_at=t, known_at=t))
    check(missing, "A01 C10", "UNPROVEN_EQUALITY_OR_DUPLICATE")
    assert missing.cid_decision == "REVIEW" and not missing.attribution.paid


def test_T14_unchecked_owner(check):
    d = single(omit(example(), "sx-campaign"))
    check(d, "A03 A06 A08 C09", "OWNER_UNKNOWN")
    assert d.usable and d.attribution.direct == "DIRECT_CONFIRMED"
    assert d.attribution.owned == d.attribution.strict == "UNKNOWN"


def test_T15_summary_without_http(check):
    axes = ("SOURCE", "MEDIUM", "CAMPAIGN", "CONTENT", "TERM")
    a = tuple(fact("sx-" + k.lower(), Comparison(k, "DUPLICATE", "HTTP", "KEY_ABSENT",
                                                 "UNOBSERVED", "UNKNOWN", True)) for k in axes)
    d = single(example() + a)
    check(d, "U02", "FIELD_COMPARISON_UNPROVEN")
    assert len(d.fields) == 5
    assert all(x.result == "UNKNOWN" and x.left_state != x.right_state for x in d.fields)


def pair():
    return tuple(fact("sx-" + name, Lead(A), lead="sx-" + name) for name in ("one", "two"))


def test_T16_contacts_do_not_merge_leads(check):
    r = run(pair())
    check(r, "N02", "NEED_UNRESOLVED")
    assert len(r.decisions) == len(r.unresolved) == 2 and not r.confirmed_needs


def test_T17_ambiguous_deal_or_order(check):
    d = single(example(stage=replace(REVIEW, deal_link="UNKNOWN")))
    check(d, "Q04", "QUALIFICATION_UNPROVEN")
    assert d.qualification == "UNKNOWN" and "DEAL_LINK_UNPROVEN" in d.limitations
    r = run(example() + (fact("sx-another", Lead(B), lead="sx-two"),
                         fact("sx-order", Order("MATCH"), lead="sx-two")))
    check(r, "C01", "CONFLICT_REQUIRES_REVIEW")
    assert len(r.decisions) == 2 and all("IDENTITY_COLLISION" in x.conflicts for x in r.decisions)


def test_T18_t0_exactly(check):
    for offset, period in ((1, "HISTORY"), (0, "BOUNDARY"), (-1, "OBSERVATION")):
        d = single(example(), meta=replace(META, t0=CREATED + offset * SEC))
        check(d, "S01", "ANALYSIS_ONLY")
        assert d.period == period


def test_T19_populated_not_equal(check):
    a = edit(example(), "sx-repeat", data=Proxy("sx-order", "DUPLICATE", Value("PRESENT"),
                                                "sx-visit", "MATCH"))
    u = Comparison("MEDIUM", "LEAD", "DEAL", "VALID", "PRESENT", "UNKNOWN", True)
    d = single(a + (fact("sx-utm", u),))
    check(d, "C10 U02", "FIELD_COMPARISON_UNPROVEN")
    assert d.fields[0].result == "UNKNOWN" and not d.usable and "EQUALITY_UNKNOWN" in d.limitations


def test_T20_safety(check, monkeypatch):
    def blocked(*args, **kwargs):
        raise AssertionError("no I/O in analytical core")

    with monkeypatch.context() as guard:
        for target, name in ((builtins, "open"), (io, "open"), (socket, "socket"),
                             (socket, "create_connection"), (sqlite3, "connect"), (os, "getenv")):
            guard.setattr(target, name, blocked)
        result = run(example(stage=REVIEW))
        out = summary_csv(result)
    check(result, "S01 Q02 C09", "ANALYSIS_ONLY")
    assert result.decisions[0].qualification == "RECHECKED"
    assert "sx-" not in out and out.endswith(",false\n")


def test_T21_unfinished_and_corrupt(check):
    old = run(example())
    for meta in (replace(META, status="RUNNING"), replace(META, status="FAILED"),
                 replace(META, stable=False), replace(META, sealed=False)):
        result = run(example(), meta=meta, previous=old)
        check(result, "G02", "UNFINISHED_GENERATION")
        assert result.status == "HOLD_LAST_GOOD" and result.last_good == old.as_of
        assert not result.decisions
    bad = evaluate(replace(synthetic(META, example()), checksum="broken"), as_of=NOW)
    check(bad, "G01", "DIGEST_MISMATCH")
    mixed = run(edit(example(), "sx-first", generation="sx-other"))
    check(mixed, "G01", "MIXED_GENERATION_OR_SCOPE")
    assert mixed.status == bad.status == "REJECT_SNAPSHOT"


def test_T22_visibility(check):
    old = run(example(), now=NOW - DAY)
    absent = run((), previous=old)
    check(absent, "G06", "NOT_OBSERVED_CURRENT")
    assert absent.missing[0].qualification == "UNKNOWN"
    assert absent.missing[0].last_seen == old.as_of and not absent.decisions
    returned = run(example(), previous=absent)
    check(returned, "C09", "VERIFIED_DUPLICATE_CHAIN")
    assert not returned.missing and returned.decisions == old.decisions
    outside = run((), previous=old, meta=replace(META, coverage=replace(FULL, start=MAIL + DAY)))
    check(outside, "G07", "OUT_OF_WINDOW")
    partial = run((), previous=old, meta=replace(META, coverage=replace(FULL, roster=False)))
    check(partial, "S01", "UNKNOWN")
    assert partial.missing[0].state == "UNKNOWN" and partial.last_good == old.as_of
    logs = run((), previous=old, meta=replace(META, status="INCOMPLETE_LOGS"))
    check(logs, "G03", "WAIT_LOGS")
    assert logs.missing[0].state == "UNKNOWN"


def test_T23_namespace(check):
    for scope in (replace(SCOPE, portal="sx-elsewhere"), replace(SCOPE, namespace="sx-rotated")):
        r = run(edit(example(), "sx-order", scope=scope))
        check(r, "G01", "MIXED_GENERATION_OR_SCOPE")
        assert r.status == "REJECT_SNAPSHOT"
    d = single(example() + (fact("sx-order-alt", Order("MATCH")),))
    check(d, "C01", "CONFLICT_REQUIRES_REVIEW")
    assert "ORDER_AMBIGUOUS" in d.conflicts


def test_T24_versions_and_naive_time(check):
    a = example() + (fact("sx-lead", Lead(A), known=NOW + SEC, version=2),)
    old = run(a)
    check(old, "G04 C09", "EXCLUDE_AS_OF")
    future = run(a, now=NOW + SEC)
    check(future, "G05 C04", "PROTECT_CRM")
    assert old.decisions[0].crm_state == "PLACEHOLDER"
    naive = run(edit(example(), "sx-lead", known_at=MAIL.replace(tzinfo=None)))
    check(naive, "G01", "TIME_REVIEW")
    conflict = single(example() + (fact("sx-lead", Lead(A)),))
    check(conflict, "C01", "CONFLICT_REQUIRES_REVIEW")
    assert "VERSION_CONFLICT" in conflict.conflicts


def test_T25_calendar_year(check):
    assert (MAIL - LEFT).days == 366
    a = edit(example(), "sx-touch", event_at=LEFT, known_at=LEFT)
    a += (fact("sx-ancient", Touch("MAIN", A, "DIRECT", "sx-campaign"), LEFT - SEC),)
    d = single(a)
    check(d, "A07", "UNIQUE_OWN_VISIT")
    assert d.attribution.paid == ("sx-touch",) and d.period == "OBSERVATION"
    gapped = replace(FULL, gaps=((LEFT + DAY, LEFT + 31 * DAY),))
    gap = single(a, meta=replace(META, coverage=gapped))
    check(gap, "A08 C07", "STRICT_UNVERIFIABLE")
    assert "PARTIAL_YEAR" in gap.limitations and gap.attribution.strict == "UNKNOWN"


def test_T26_shared_need(check):
    a = pair() + tuple(fact("sx-need-" + k, Need("sx-shared", True), lead="sx-" + k)
                       for k in ("one", "two"))
    r = run(a * 2)
    check(r, "N01 G05", "CONFIRMED_NEED")
    assert len(r.decisions) == 2 and r.confirmed_needs == ("sx-shared",)
    assert not r.unresolved


def test_T27_one_message_two_scenarios(check):
    a = example() + (fact("sx-provider", Integration("YES"), quality="PROVIDER"),)
    d = single(a)
    check(d, "I01 I02 C09", "PROVIDER_CONFIRMED")
    assert (d.originals, d.registrations, d.duplicates) == (1, 2, 1)
    assert d.integration == Integration("YES", "UNKNOWN", "UNKNOWN", "UNKNOWN")


def test_T28_separate_transmission_and_application(check):
    a = example()
    for n, state in enumerate((Integration(sent="YES"), Integration(sent="YES", received="YES"),
                               Integration(sent="YES", received="YES", applied="YES")), 1):
        a += (fact("sx-http", state, known=CREATED + n * DAY, version=n),)
        d = single(a)
        check(d, "I02" if n < 3 else "S01", "DELIVERY_STEPS_UNPROVEN" if n < 3 else "ANALYSIS_ONLY")
        assert d.integration == state
    unproven = single(example() + (fact("sx-provider", Integration("YES", "YES", "YES", "YES"),
                                        quality="PROVIDER"),))
    check(unproven, "I02", "DELIVERY_STEPS_UNPROVEN")
    assert unproven.integration.applied == "UNKNOWN"


def test_T29_set_differences(check):
    delta = compare(cohort("abc"), cohort("bcd"))
    check(delta, "D01", "SAME_SCOPE_AND_WINDOW")
    assert delta.added == ("sx-d",) and delta.dropped == ("sx-a",) and delta.net == 0
    assert len(delta.intersection) == 2 and len(delta.union) == 4
    missing = compare(None, cohort("bcd"))
    check(missing, "D02", "MISSING_BASE")
    assert missing.status == "UNKNOWN" and missing.net is None and missing.added is None


@pytest.mark.parametrize("state,rule,expected,reason", [
    ("ACCESS_DENIED", "C03", "INCOMPLETE", "ORDER_UNPROVEN"),
    ("VALID", "C04", "KEEP_CRM", "PROTECT_CRM"),
    ("INVALID", "C05", "REVIEW", "CRM_FIELD_REVIEW"),
    ("KEY_ABSENT", "C05", "REVIEW", "CRM_FIELD_REVIEW"),
    ("UNOBSERVED", "C06", "INCOMPLETE", "CRM_UNOBSERVED"),
])
def test_T30_missing_crm_states(check, state, rule, expected, reason):
    d = single((fact("sx-lead", Lead(A if state == "VALID" else Value(state))),),
               meta=replace(META, status="INCOMPLETE_LOGS"))
    check(d, rule, reason)
    assert d.cid_decision == expected and d.crm_state == state


def test_T31_primary_or_number_conflict(check):
    for ref, obj in (("sx-first", Proxy("sx-order", "PRIMARY", B)),
                     ("sx-repeat", Proxy("sx-order", "DUPLICATE", A, "sx-visit", "MISMATCH"))):
        d = single(edit(example(EMPTY), ref, data=obj))
        check(d, "C01", "CONFLICT_REQUIRES_REVIEW")
        assert d.conflicts and not d.usable


def test_T32_complete_vs_partial_no_visit(check):
    a = omit(example(), "sx-dynamic", "sx-visit", "sx-repeat", "sx-touch")
    full = single(a)
    check(full, "C08", "NO_VISIT")
    partial = single(a, meta=replace(META, coverage=replace(FULL, proxies=False)))
    check(partial, "C07", "REQUIRED_FACTS_INCOMPLETE")
    assert full.cid_decision == "NO_RECOVERY" and partial.cid_decision == "INCOMPLETE"


def test_T33_missing_mail_boundary(check):
    a = omit(example(), "sx-static", "sx-dynamic")
    d = single(a)
    check(d, "C07", "REQUIRED_FACTS_INCOMPLETE")
    assert not d.usable and d.cutoff is None and d.attribution.strict == "UNKNOWN"
    valid = single(omit(example(A), "sx-static", "sx-dynamic"))
    check(valid, "A02", "PROVISIONAL")
    assert valid.attribution.provisional == ("sx-touch",) and not valid.attribution.paid


def test_T34_revocation(check):
    a = example(stage=REVIEW)
    prior = run(a, now=MAIL + DAY)
    check(prior, "Q02", "BUSINESS_RECHECKED")
    r = run(a + (fact("sx-review", Qualification("REVOKED", historical=True),
                      MAIL + DAY * 2, version=2),), previous=prior)
    check(r, "Q01", "REVOKED")
    assert r.decisions[0].qualification == "REVOKED" and r.decisions[0].historical
    assert prior.decisions[0].qualification == "RECHECKED"
    assert r.decisions[0].attribution == prior.decisions[0].attribution


def test_T35_routes(check):
    r = run(example())
    route = route_count(r, "BOTH")
    check(route, "D01", "DISTINCT_LEADS")
    assert route.leads == route.linked == 1 and route.missing_share == 0
    assert route_count(r, "PLAIN").missing_share is None


def test_T36_verified_fields(check):
    a = tuple(fact("sx-" + axis.lower(), Comparison(axis, "METRIKA", "ROISTAT", "PRESENT",
                                                   "PRESENT", relation, True))
              for axis, relation in (("SOURCE", "MATCH"), ("TERM", "MISMATCH")))
    d = single(example() + a)
    check(d, "U01", "EXPLICIT_FIELD_COMPARISON")
    assert {v.axis: v.result for v in d.fields} == {"SOURCE": "MATCH", "TERM": "MISMATCH"}
    assert d.crm_state == "PLACEHOLDER"


def test_T37_no_repeated_work(check):
    a = example() + (fact("sx-another", Lead(B), lead="sx-two"),)
    prior = run(a)
    replay = run(a, previous=prior)
    assert replay == prior and replay.reevaluated == ()
    late = fact("sx-late", Proxy("sx-order", "DUPLICATE", A, "sx-visit", "MATCH"), NOW - DAY)
    r = run(a + (late, late), previous=replay)
    check(r, "G05 S01", "DUPLICATES_OR_REVISIONS")
    assert r.reevaluated == ("sx-one",) and len(r.decisions) == 2


def test_T38_control_is_not_main(check):
    a = edit(example(A), "sx-touch", data=Touch("CONTROL", A, "DIRECT", "sx-campaign"))
    d = single(a)
    check(d, "A06", "CONTROL_COUNTER")
    assert d.attribution.owned == "OUT_OF_SCOPE" and d.attribution.strict == "NO"
    own = single(example(A))
    check(own, "A05", "OWNERSHIP_CONFIRMED")
    assert own.attribution.owned == "CONFIRMED"


def test_T39_closed_schema_and_export(check):
    rejected = run(example(), meta=replace(META, schema="unrecognized"))
    check(rejected, "G01", "UNSUPPORTED_SCHEMA")
    wrong = run(edit(example(), "sx-lead", ref="=unsafe"))
    check(wrong, "G01", "SCHEMA_VIOLATION")
    with pytest.raises(ValueError):
        summary_csv(wrong)
    r = run(example())
    out = summary_csv(r)
    assert not any(v.startswith(("=", "+", "-", "@")) for row in csv.reader(io.StringIO(out)) for v in row)
    with pytest.raises(ValueError):
        summary_csv(replace(r, decisions=(replace(r.decisions[0], qualification="=unsafe"),)))
