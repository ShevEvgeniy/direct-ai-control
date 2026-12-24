"""Boundary for typed, attested synthetic inputs. No file or configuration reader."""
import hashlib
import re
from collections import defaultdict
from dataclasses import dataclass, fields, is_dataclass
from datetime import datetime, timedelta, timezone
from types import UnionType
from typing import Literal, get_args, get_origin

from .model import (Batch, Campaign, Comparison, Fact, Integration, Lead, Mail, Manifest,
                    Need, Order, Proxy, Qualification, Touch, Value, Visit)

MSK = timezone(timedelta(hours=3))
SOURCES = {Lead: "sx-crm", Qualification: "sx-crm", Need: "sx-review",
           Mail: "sx-roistat", Order: "sx-roistat", Proxy: "sx-roistat",
           Visit: "sx-roistat", Touch: "sx-metrika", Campaign: "sx-direct",
           Comparison: "sx-proof", Integration: "sx-proof"}


def symbol(value):
    return type(value) is str and re.fullmatch(r"sx-[a-z]+(?:-[a-z]+)*", value) is not None and len(value) <= 64


def aware(value):
    return type(value) is datetime and value.utcoffset() is not None


def valid(value, spec):
    """Closed schema: no unknown columns, arbitrary strings or truthy substitutes."""
    origin, args = get_origin(spec), get_args(spec)
    if origin is Literal:
        return type(value) is str and value in args
    if origin is UnionType:
        return any(valid(value, x) for x in args)
    if origin is tuple:
        if type(value) is not tuple:
            return False
        if args[-1] is Ellipsis:
            return all(valid(v, args[0]) for v in value)
        return len(value) == len(args) and all(valid(v, t) for v, t in zip(value, args))
    if spec is str:
        return symbol(value)
    if type(value) is not spec:
        return False
    if is_dataclass(spec):
        return all(valid(getattr(value, f.name), f.type) for f in fields(spec))
    return True


def year_shift(moment, years):
    local = moment.astimezone(MSK)
    year = local.year + years
    try:
        return local.replace(year=year)
    except ValueError:  # February 29 in a non-leap year
        return local.replace(year=year, day=28)


def digest(*items):
    return hashlib.sha256(repr(items).encode("utf-8")).hexdigest()


def checksum(manifest, facts):
    return digest(manifest, sorted(map(repr, facts)))


def synthetic(manifest: Manifest, facts: tuple[Fact, ...]) -> Batch:
    """Seal a synthetic generation. Not an authenticity or authorization check."""
    return Batch(manifest, facts, checksum(manifest, facts))


def gate(batch, as_of):
    if not aware(as_of):
        return "G01", "TIME_REVIEW"
    if type(batch) is not Batch or not valid(batch.manifest, Manifest):
        return "G01", "UNSUPPORTED_SCHEMA"
    m = batch.manifest
    c = m.coverage
    if not m.synthetic or not valid(batch.facts, tuple[Fact, ...]):
        return "G01", "SCHEMA_VIOLATION"
    if not all(aware(t) for t in (m.t0, c.start, c.until, *(v for gap in c.gaps for v in gap))):
        return "G01", "TIME_REVIEW"
    if c.roster_window and (not all(aware(t) for t in c.roster_window)
                            or c.roster_window[0] >= c.roster_window[1]):
        return "G01", "INVALID_ROSTER_WINDOW"
    if c.start >= c.until or any(start >= end for start, end in c.gaps):
        return "G01", "INVALID_WINDOW"
    for x in batch.facts:
        if x.scope != m.scope or x.generation != m.generation:
            return "G01", "MIXED_GENERATION_OR_SCOPE"
        if x.version < 1 or x.source != SOURCES[type(x.data)]:
            return "G01", "INVALID_PROVENANCE"
        if not aware(x.known_at) or not aware(x.event_at):
            return "G01", "TIME_REVIEW"
        if isinstance(x.data, Qualification) and x.data.deal_at is not None and not aware(x.data.deal_at):
            return "G01", "TIME_REVIEW"
        cid = getattr(x.data, "cid", Value())
        if cid.token is not None and cid.state != "VALID":
            return "G01", "INVALID_TOKEN_STATE"
    if type(batch.checksum) is not str or batch.checksum != checksum(m, batch.facts):
        return "G01", "DIGEST_MISMATCH"
    if m.status in ("RUNNING", "FAILED") or not m.sealed or not m.stable:
        return "G02", "UNFINISHED_GENERATION"
    return None


@dataclass(frozen=True)
class Selected:
    facts: tuple[Fact, ...]
    conflicts: tuple[str, ...]
    uncertain: bool
    prior_reviews: tuple[Fact, ...]


def select(facts, as_of):
    """Facts use immutable source identities. Revisions never resolve identity collisions."""
    versions = defaultdict(list)
    conflicts = defaultdict(set)
    uncertain, history = set(), defaultdict(list)
    rules = set()
    for x in facts:
        if x.known_at > as_of or x.event_at > as_of:
            rules.add("G04")
            continue
        kind = type(x.data)
        role = x.data.role if kind is Proxy else ""
        versions[x.source, kind, role, x.ref].append(x)
    chosen = defaultdict(list)
    for group in versions.values():
        owners = {x.lead for x in group}
        # A campaign may be independently attested for each lead.
        if len(owners) != 1 and not isinstance(group[0].data, Campaign):
            for lead in owners:
                conflicts[lead].add("IDENTITY_COLLISION")
        for lead in owners:
            # Equal instants can have different UTC offsets. Pick a stable representation.
            items = sorted((x for x in group if x.lead == lead), key=repr)
            if len(items) > 1:
                rules.add("G05")
            top = max(x.version for x in items)
            latest = {x for x in items if x.version == top}
            if len(set(items)) != len({x.version for x in items}):
                conflicts[lead].add("VERSION_CONFLICT")
            if any(y.known_at < x.known_at for x in items for y in latest if x.version < top):
                conflicts[lead].add("REVISION_ORDER_CONFLICT")
            # Keep contradictory top revisions as evidence, never break a tie by input order.
            for item in latest:
                if (item.quality == "UNVERIFIED" or item.event_at > item.known_at
                        or (item.quality == "PROVIDER" and not isinstance(item.data, Integration))):
                    uncertain.add(lead)
                else:
                    chosen[lead].append(item)
            for old in items:
                if (isinstance(old.data, Qualification) and old.quality == "VERIFIED"
                        and old.version < top and old.event_at <= old.known_at):
                    history[lead].append(old)
    result = {}
    for key in sorted(chosen.keys() | uncertain | conflicts.keys()):
        values = tuple(sorted(chosen[key], key=repr))
        result[key] = Selected(values, tuple(sorted(conflicts[key])), key in uncertain,
                               tuple(sorted(set(history[key]), key=repr)))
    return result, rules
