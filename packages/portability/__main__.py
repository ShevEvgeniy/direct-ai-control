"""Offline CLI. Print counters only. Never start a scheduled job or open credentials."""
import argparse
import csv
import json
from pathlib import Path
from .replay import CRM, TRACKING, Projection, reconcile, validate

EXAMPLES = Path(__file__).resolve().parents[2] / "examples" / "portability"


def unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate json key")
    return obj


def read_json(p):
    return json.loads(p.read_text(encoding="utf-8-sig"), object_pairs_hook=unique)


def example(crm, tracking):
    return {"version": 1, "project": "demo", "crm": read_json(EXAMPLES / (crm + ".json")),
            "tracking": read_json(EXAMPLES / (tracking + ".json"))}


def rows(path, spec):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, strict=True)
        header = reader.fieldnames or []
        if len(header) != 5 or set(header) != set(spec["columns"].values()):
            raise ValueError("expected the five mapped columns")
        for row in reader:
            if None in row or None in row.values():
                raise ValueError("bad row")
            yield row


def run(profile, directory):
    validate(profile)
    def source(role):
        spec = profile[role]
        return Projection(spec, rows(directory / (spec["provider"] + ".csv"), spec))
    return reconcile(profile, source("crm"), source("tracking"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for action in ("demo", "template"):
        cmd = sub.add_parser(action)
        cmd.add_argument("--crm", default=CRM[0], choices=CRM)
        cmd.add_argument("--tracking", default=TRACKING[0], choices=TRACKING)
    sub.add_parser("check").add_argument("directory", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "check":
            directory = args.directory.resolve(strict=True)
            if any((p / ".git").exists() for p in (directory, *directory.parents)):
                raise ValueError("private files inside git")
            result = run(read_json(directory / "profile.json"), directory)
        else:
            profile = example(args.crm, args.tracking)
            result = profile if args.command == "template" else run(profile, EXAMPLES)
    except (KeyError, ValueError, TypeError, AttributeError, OSError, csv.Error) as exc:
        reason = str(exc) if type(exc) is ValueError and not isinstance(exc, json.JSONDecodeError) else ""
        parser.exit(2, "Invalid offline input. Check profile, scope and columns. " + reason + "\n")
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
