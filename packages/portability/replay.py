"""Reconcile two explicitly scoped, pseudonymous projections in memory."""
from collections import defaultdict
from dataclasses import dataclass
from typing import Iterable, Mapping, Protocol
import re

TOKEN = re.compile(r"[A-Za-z0-9_.:-]{1,100}")
CRM = ("bitrix24", "amocrm")
TRACKING = ("roistat", "calltouch")


def token(s):
    if not isinstance(s, str) or not TOKEN.fullmatch(s):
        raise ValueError("invalid reference")
    return s


@dataclass(frozen=True)
class Record:
    project: str
    account: str
    provider: str
    ref: str
    link: str
    value: str


class Reader(Protocol):
    def read(self) -> Iterable[Record]: ...


@dataclass
class Projection:
    """CSV or in-memory rows. Column names are supplied by the profile."""
    spec: dict
    rows: Iterable[Mapping[str, str]]

    def read(self):
        spec = self.spec
        for row in self.rows:
            fields = {key: row[col] for key, col in spec["columns"].items()}
            if fields["account"] != spec["account"]:
                raise ValueError("account mismatch")
            yield Record(provider=spec["provider"], **fields)


def validate(profile):
    if (set(profile) != {"version", "project", "crm", "tracking"}
            or type(profile["version"]) is not int or profile["version"] != 1):
        raise ValueError("unsupported profile")
    token(profile["project"])
    for role, providers in (("crm", CRM), ("tracking", TRACKING)):
        spec = profile[role]
        keys = {"provider", "account", "columns"}
        if role == "crm":
            keys.add("status_map")
        if set(spec) != keys or spec["provider"] not in providers:
            raise ValueError("unsupported provider")
        token(spec["account"])
        cols = spec["columns"]
        if (set(cols) != {"project", "account", "ref", "link", "value"}
                or any(not isinstance(c, str) or not c.strip() for c in cols.values())
                or len(set(cols.values())) != len(cols)):
            raise ValueError("invalid columns")
    statuses = profile["crm"]["status_map"]
    if not isinstance(statuses, dict) or not statuses:
        raise ValueError("missing map")
    for key, status in statuses.items():
        if not token(key) or status not in ("yes", "no", "unknown"):
            raise ValueError("invalid status")


def reconcile(profile, crm: Reader, tracking: Reader):
    """Join only on a prevalidated shared event reference, never by visitor/time."""
    validate(profile)
    groups = {}
    out = {"mode": "offline", "ready_to_send": False, "repeats": 0,
           "matched": 0, "unmatched": 0, "ambiguous": 0, "unknown_status": 0,
           "matched_with_positive_status": 0, "unlinked_tracking": 0}
    for role, reader in (("crm", crm), ("tracking", tracking)):
        spec = profile[role]
        seen = {}
        by_link = defaultdict(list)
        for r in reader.read():
            if (r.project, r.account, r.provider) != (
                    profile["project"], spec["account"], spec["provider"]):
                raise ValueError("scope mismatch")
            token(r.ref)
            for item in (r.link, r.value):
                if item != "":
                    token(item)
            if r.ref in seen:
                if seen[r.ref] != r:
                    raise ValueError("conflicting event")
                out["repeats"] += 1
                continue
            seen[r.ref] = r
            by_link[r.link].append(r)
        groups[role] = by_link
        out[role + "_rows"] = len(seen)
    for link, leads in groups["crm"].items():
        touches = groups["tracking"].get(link, []) if link else []
        for lead in leads:
            status = profile["crm"]["status_map"].get(lead.value, "unknown")
            out["unknown_status"] += int(status == "unknown")
            if not touches:
                out["unmatched"] += 1
            elif len(leads) != 1 or len(touches) != 1:
                out["ambiguous"] += 1
            elif not touches[0].value:
                out["unmatched"] += 1
            else:
                out["matched"] += 1
                out["matched_with_positive_status"] += int(status == "yes")
    out["unlinked_tracking"] = sum(len(v) for key, v in groups["tracking"].items()
                                   if not key or key not in groups["crm"])
    return out
