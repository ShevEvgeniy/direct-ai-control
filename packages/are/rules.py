"""Pure per-lead decisions. Evidence tokens are compared, never emitted."""
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime

from .model import (Attribution, Campaign, Comparison, Decision, FieldResult,
                    Integration, Lead, Mail, Manifest, Need, Order, Proxy,
                    Qualification, Value, Visit, Touch)
from .snapshot import Selected, year_shift


@dataclass
class Trace:
    rules: set[str] = field(default_factory=lambda: {"S01"})
    reasons: set[str] = field(default_factory=lambda: {"ANALYSIS_ONLY"})
    limits: set[str] = field(default_factory=set)
    conflicts: set[str] = field(default_factory=set)

    def mark(self, rule, reason, result):
        self.rules.add(rule)
        self.reasons.add(reason)
        return result


def token(value):
    return value.token if value.state == "VALID" else None


def only(items):
    return items[0] if len(items) == 1 else None


def linked_evidence(rows, trace):
    orders, mails, proxies = rows[Order], rows[Mail], rows[Proxy]
    primary = [p for p in proxies if p.data.role == "PRIMARY"]
    duplicates = [p for p in proxies if p.data.role == "DUPLICATE"]
    keys = {o.ref for o in orders} | {r.data.order for r in mails + proxies}
    if len(keys) > 1 or any(o.data.link == "MISMATCH" for o in orders):
        trace.conflicts.add("ORDER_AMBIGUOUS")
    if len(primary) > 1:
        trace.conflicts.add("MULTIPLE_PRIMARY")
    order_ok = len(orders) == 1 and orders[0].data.link == "MATCH" and len(keys) == 1
    linked = {m.data.visit for m in mails if m.data.visit}
    initial = {m.data.visit for m in mails if m.data.visit and m.data.first}
    # A visit from an unrelated follow-up must not support the first message.
    visits = [v for v in rows[Visit] if v.ref in linked]
    by_ref = {v.ref: v for v in visits}
    good = set()
    if not linked and any(p.data.visit for p in proxies):
        trace.limits.add("UNRESOLVED_PROXY_VISIT")
    for dup in duplicates:
        d = dup.data
        if d.number_match == "MISMATCH" or (linked and d.visit and d.visit not in linked):
            trace.conflicts.add("DUPLICATE_VISIT_MISMATCH")
        if d.visit in by_ref and d.visit in initial and d.number_match == "MATCH":
            visit_token = token(by_ref[d.visit].data.cid)
            if visit_token and visit_token == token(d.cid):
                good.add(visit_token)
        if primary and dup.event_at < primary[0].event_at:
            trace.limits.add("TIME_REVIEW")
    values = [r.data.cid for r in rows[Lead] + proxies + visits]
    if len({token(v) for v in values if token(v)}) > 1:
        trace.conflicts.add("COMPETING_IDENTIFIERS")
    if any(v.state in ("PRESENT", "VALID") and not token(v) for v in values):
        trace.limits.add("EQUALITY_UNKNOWN")
    if any(v.state in ("UNOBSERVED", "ACCESS_DENIED") for v in
           [p.data.cid for p in proxies + visits]):
        trace.limits.add("FIELD_UNOBSERVED")
    if any(p.data.number_match == "MISMATCH" or
           (p.data.visit and linked and p.data.visit not in linked) for p in primary):
        trace.conflicts.add("PRIMARY_VISIT_MISMATCH")
    relation = bool(order_ok and len(good) == 1 and len(linked) == len(by_ref)
                    and not trace.conflicts and not trace.limits.intersection(
                        {"EQUALITY_UNKNOWN", "FIELD_UNOBSERVED", "TIME_REVIEW"}))
    return primary, duplicates, visits, linked, order_ok, next(iter(good)) if relation else None


def cid_rule(crm, trace, *, relation, order_ok, linked, visits, primary, complete,
             log_complete, time_ok, same_main, waiting):
    decide = trace.mark
    if trace.conflicts:
        return decide("C01", "CONFLICT_REQUIRES_REVIEW", "CONFLICT")
    if crm.state == "ACCESS_DENIED":
        trace.limits.add("LEAD_ACCESS_DENIED")
        if relation and len(linked) == 1 and time_ok:
            return decide("C02", "VERIFIED_ORDER_ONLY", "ORDER_ONLY")
        return decide("C03", "ORDER_UNPROVEN", "INCOMPLETE")
    if crm.state == "VALID":
        return decide("C04", "PROTECT_CRM", "KEEP_CRM")
    if crm.state in ("INVALID", "KEY_ABSENT"):
        return decide("C05", "CRM_FIELD_REVIEW", "REVIEW")
    if crm.state not in ("EMPTY", "PLACEHOLDER"):
        return decide("C06", "CRM_UNOBSERVED", "INCOMPLETE")
    if not (complete and primary and order_ok and len(linked) == len(visits)):
        return decide("C07", "REQUIRED_FACTS_INCOMPLETE", "INCOMPLETE")
    if not time_ok:
        if "AMBIGUOUS_TIME" in trace.limits:
            return decide("C10", "AMBIGUOUS_TIME", "REVIEW")
        return decide("C07", "REQUIRED_FACTS_INCOMPLETE", "INCOMPLETE")
    if not linked and "UNRESOLVED_PROXY_VISIT" in trace.limits:
        return decide("C10", "MISSING_MAIL_RELATION", "REVIEW")
    if not linked:
        return decide("C08", "NO_VISIT", "NO_RECOVERY")
    if all(v.data.cid.state in ("EMPTY", "ABSENT") for v in visits):
        return decide("C08", "VISIT_WITHOUT_CID", "NO_RECOVERY")
    if not log_complete:
        return decide("C07", "WAIT_LOGS" if waiting else "INSUFFICIENT_LOGS", "INCOMPLETE")
    if relation and same_main:
        return decide("C09", "VERIFIED_DUPLICATE_CHAIN", "RECOVERED_ANALYTICS")
    return decide("C10", "UNPROVEN_EQUALITY_OR_DUPLICATE", "REVIEW")


def advertising(rows, eligible, cutoff, created, complete, trace):
    prior, excluded, provisional = [], [], []
    paid, own = [], []
    uncertain_owner = False
    for h in eligible:
        if h.event_at >= (cutoff or created):
            excluded.append(h.ref)
            trace.mark("A01", "EXCLUDED_NON_PRE", None)
            if h.event_at == cutoff:
                trace.limits.add("AMBIGUOUS_TIME")
            continue
        if cutoff is None:
            provisional.append(h.ref)
            trace.mark("A02", "PROVISIONAL", None)
            continue
        prior.append(h)
        if h.data.channel != "DIRECT":
            if h.data.channel == "UNKNOWN":
                complete = False
                trace.limits.add("TRAFFIC_UNKNOWN")
            continue
        paid.append(h.ref)
        trace.mark("A03", "DIRECT_TOUCH", None)
        if h.data.counter != "MAIN":
            trace.mark("A06", "CONTROL_COUNTER", None)
            continue
        campaign = only([c for c in rows[Campaign] if c.ref == h.data.campaign])
        if campaign and campaign.data.owned == campaign.data.linked_main == "YES":
            own.append(h.ref)
            trace.mark("A05", "OWNERSHIP_CONFIRMED", None)
        elif campaign and "NO" in (campaign.data.owned, campaign.data.linked_main):
            trace.mark("A06", "OTHER_CAMPAIGN", None)
        else:
            uncertain_owner = True
            trace.limits.add("OWNER_UNKNOWN")
            trace.mark("A06", "OWNER_UNKNOWN", None)
    complete = complete and not trace.conflicts and "AMBIGUOUS_TIME" not in trace.limits
    direct = "DIRECT_CONFIRMED" if paid else trace.mark(
        "A04", "NO_DIRECT_IN_SCOPE" if complete else "INCOMPLETE_TOUCHES",
        "NONE_OBSERVED" if complete else "UNKNOWN")
    if own:
        owned = "CONFIRMED"
    elif uncertain_owner:
        owned = "UNKNOWN"
    elif paid:
        owned = "OUT_OF_SCOPE"
    else:
        owned = direct
    if not complete or (len(prior) == 1 and uncertain_owner):
        strict = trace.mark("A08", "STRICT_UNVERIFIABLE", "UNKNOWN")
    else:
        yes = len(prior) == len(own) == 1
        strict = trace.mark("A07", "UNIQUE_OWN_VISIT" if yes else "NOT_UNIQUE_OWN_VISIT",
                            "YES" if yes else "NO")
    latest = max((v.event_at for v in prior), default=None)
    return Attribution(direct, owned, strict, tuple(sorted(v.ref for v in prior)),
                       tuple(sorted(paid)), tuple(sorted(own)),
                       tuple(sorted(v.ref for v in prior if v.event_at == latest)),
                       tuple(sorted(excluded)), tuple(sorted(provisional)), complete)


def business(reviews, created, prior, trace):
    historical = prior or any(r.data.historical for r in reviews)
    stages = {r.data.stage for r in reviews}
    if stages.intersection({"JUNK", "REVOKED"}):
        result = "JUNK" if "JUNK" in stages else "REVOKED"
        return trace.mark("Q01", result, result), historical
    if len(reviews) == 1:
        r = reviews[0]
        q = r.data
        if q.deal_access == "ACCESS_DENIED":
            trace.limits.add("DEAL_ACCESS_DENIED")
        if q.deal_link != "MATCH":
            trace.limits.add("DEAL_LINK_UNPROVEN")
        if (q.stage == "CONVERTED" and q.history_complete and q.links_complete
                and q.direction == q.recipient == q.manager == q.no_exit == q.unique == "YES"
                and q.deal_link == "MATCH" and q.deal_access == "VALID"
                and q.entries == q.deals == 1 and q.deal_at is not None
                and created <= q.deal_at <= r.event_at):
            return trace.mark("Q02", "BUSINESS_RECHECKED", "RECHECKED"), historical
    elif len(reviews) > 1:
        trace.limits.add("BUSINESS_REVIEW_AMBIGUOUS")
    if historical:
        return trace.mark("Q03", "PRIOR_ONLY", "HISTORICAL_ONLY"), True
    return trace.mark("Q04", "QUALIFICATION_UNPROVEN", "UNKNOWN"), False


def field_proofs(rows, trace):
    output = []
    for r in rows:
        u = r.data
        comparable = (u.same_touch and u.left != u.right and u.equal != "UNKNOWN"
                      and {u.left_state, u.right_state} <= {"VALID", "PRESENT"})
        result = (trace.mark("U01", "EXPLICIT_FIELD_COMPARISON", u.equal) if comparable
                  else trace.mark("U02", "FIELD_COMPARISON_UNPROVEN", "UNKNOWN"))
        output.append(FieldResult(r.ref, u.axis, u.left, u.right, u.left_state, u.right_state, result))
    return tuple(output)


def provider(rows, trace):
    flags = {}
    for key in ("two_scenarios", "sent", "received", "applied"):
        values = {getattr(x.data, key) for x in rows
                  if key == "two_scenarios" or x.quality == "VERIFIED"} - {"UNKNOWN"}
        flags[key] = next(iter(values)) if len(values) == 1 else "UNKNOWN"
        if len(values) > 1:
            trace.limits.add("INTEGRATION_CONTRADICTION")
    if flags["two_scenarios"] == "YES":
        trace.mark("I01", "PROVIDER_CONFIRMED", None)
    if "UNKNOWN" in (flags["sent"], flags["received"], flags["applied"]):
        trace.mark("I02", "DELIVERY_STEPS_UNPROVEN", None)
    return Integration(**flags)


def decide(key: str, group: Selected, manifest: Manifest, as_of: datetime, fingerprint: str) -> Decision:
    rows = defaultdict(list)
    for fact in group.facts:
        rows[type(fact.data)].append(fact)
    trace = Trace(conflicts=set(group.conflicts))
    leads = rows[Lead]
    created = min(v.event_at for v in leads)
    if len(leads) > 1:
        trace.conflicts.add("AMBIGUOUS_LEAD")
    crm = leads[0].data.cid if len(leads) == 1 else Value()
    period = "HISTORY" if created < manifest.t0 else "BOUNDARY" if created == manifest.t0 else "OBSERVATION"
    primary, duplicates, visits, linked, order_ok, agreed = linked_evidence(rows, trace)
    mails = rows[Mail]
    first = [v for v in mails if v.data.first]
    originals = {m.data.original for m in mails}
    email = len(leads) == 1 and leads[0].data.channel == "EMAIL"
    cutoff = created
    if email:
        roots = {m.data.original for m in first}
        cutoff = min((r.event_at for r in first), default=None)
        if cutoff and any(m.data.visit == v.ref and v.event_at >= m.event_at
                          for m in mails for v in visits):
            trace.limits.add("TIME_REVIEW")
        if (not cutoff or len(roots) != 1 or None in roots or cutoff > created
                or not manifest.coverage.mail or not order_ok):
            cutoff = None
            trace.limits.add("MAIL_BOUNDARY_UNKNOWN")
        if cutoff and any(r.event_at < cutoff for r in mails):
            trace.limits.add("TIME_REVIEW")
            cutoff = None
    boundary = cutoff or created
    left = year_shift(boundary, -1)
    cov = manifest.coverage
    covered = (cov.start <= left and cov.until >= boundary
               and not any(start < boundary and end > left for start, end in cov.gaps))
    waiting = manifest.status == "INCOMPLETE_LOGS" or cov.until < boundary
    if waiting:
        trace.limits.add("WAIT_LOGS")
    if not covered:
        trace.limits.add("PARTIAL_YEAR")
    if as_of < year_shift(created, 1):
        trace.limits.add("IMMATURE_COHORT")
    if any(v.data.cid.state in ("VALID", "PRESENT") and not token(v.data.cid)
           for v in rows[Touch] if left <= v.event_at < boundary):
        trace.limits.add("UNRESOLVED_TOUCH_KEY")
    if not cov.control or not cov.main:
        trace.limits.add("COUNTER_COVERAGE")
    if group.uncertain:
        trace.limits.add("UNVERIFIED_FACT")
    if not cov.proxies or not cov.visits or not cov.orders or not order_ok:
        trace.limits.add("ROISTAT_INCOMPLETE")
    if cutoff and any(v.event_at == cutoff for v in visits):
        trace.limits.add("AMBIGUOUS_TIME")
    if cutoff and any(v.event_at >= cutoff for v in visits):
        trace.mark("A01", "EXCLUDED_NON_PRE", None)
    if any(p.event_at < boundary for p in primary) or any(v.event_at >= boundary for v in visits):
        trace.limits.add("TIME_REVIEW")
    if any(v.event_at < left for v in visits):
        trace.limits.add("LINK_OUTSIDE_YEAR")
    main_complete = covered and cov.main and not waiting and "UNRESOLVED_TOUCH_KEY" not in trace.limits
    complete = (email and cov.proxies and cov.orders and cov.visits and cov.mail and not group.uncertain
                and not trace.limits.intersection({"FIELD_UNOBSERVED", "LINK_OUTSIDE_YEAR"}))
    candidate = token(crm) or agreed
    matching = [t for t in rows[Touch] if candidate and token(t.data.cid) == candidate
                and t.event_at >= left]
    main = any(t.data.counter == "MAIN" and t.event_at < boundary for t in matching)
    cid = cid_rule(crm, trace, relation=agreed is not None, order_ok=order_ok, linked=linked,
                   visits=visits, primary=primary, complete=complete, waiting=waiting,
                   log_complete=main_complete, time_ok=cutoff is not None and "TIME_REVIEW" not in trace.limits,
                   same_main=main)
    usable = cid in ("KEEP_CRM", "RECOVERED_ANALYTICS")
    linked_key = (usable or cid == "ORDER_ONLY") and candidate is not None
    # An unusable key cannot sponsor a paid touch. Retain explicit late exclusions.
    eligible = matching if linked_key else [t for t in matching if t.event_at >= boundary]
    ad = advertising(rows, eligible, cutoff, created,
                     linked_key and main_complete and cov.control and cutoff is not None
                     and not group.uncertain, trace)
    historical_proof = any(
        x.data.historical or business([x], created, False, Trace())[0] == "RECHECKED"
        for x in group.prior_reviews)
    qualification, historical = business(rows[Qualification], created, historical_proof, trace)
    if trace.conflicts.intersection({"VERSION_CONFLICT", "IDENTITY_COLLISION",
                                     "REVISION_ORDER_CONFLICT", "AMBIGUOUS_LEAD"}):
        trace.limits.add("QUARANTINED")
        if qualification not in ("JUNK", "REVOKED"):
            trace.rules.difference_update({"Q02", "Q03"})
            trace.reasons.difference_update({"BUSINESS_RECHECKED", "PRIOR_ONLY"})
            qualification = trace.mark("Q04", "QUALIFICATION_UNPROVEN", "UNKNOWN")
    needs = {v.data.key for v in rows[Need] if v.data.confirmed}
    need = next(iter(needs)) if len(needs) == 1 and "QUARANTINED" not in trace.limits else None
    if not need:
        trace.mark("N02", "NEED_UNRESOLVED", None)
    else:
        trace.mark("N01", "CONFIRMED_NEED", None)
    integration = provider(rows[Integration], trace)
    comparisons = field_proofs(rows[Comparison], trace)
    routes = {x.data.route for x in mails}
    route = next(iter(routes)) if len(routes) == 1 else "UNKNOWN"
    mail_link = ("YES" if visits and order_ok else "NO" if cov.mail and cov.visits and mails
                 and not linked and order_ok and not group.uncertain
                 and "UNRESOLVED_PROXY_VISIT" not in trace.limits else "UNKNOWN")
    quality = {"KEEP_CRM": "CRM_VALID", "RECOVERED_ANALYTICS": "VERIFIED_CHAIN",
               "ORDER_ONLY": "ORDER_PROOF", "CONFLICT": "DISPUTED"}.get(cid, "UNKNOWN")
    return Decision(
        key, created, cutoff, period, crm.state, cid, quality, usable, tuple(sorted(linked)),
        tuple(sorted({v.data.channel for v in visits})), ad, qualification, historical, need,
        len(mails), len(originals) if originals and None not in originals else None,
        len(duplicates), len(duplicates) if order_ok and "QUARANTINED" not in trace.limits else 0,
        route, mail_link, integration, comparisons,
        tuple((x.source, x.ref, x.version, x.quality) for x in group.facts + group.prior_reviews),
        tuple(sorted(trace.rules)), tuple(sorted(trace.reasons)), tuple(sorted(trace.limits)),
        tuple(sorted(trace.conflicts)), fingerprint)
