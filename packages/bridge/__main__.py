"""Read ephemeral strict JSON lines; output aggregate counts only."""
import argparse
import json
import os
from pathlib import Path
import sys
from .core import run
from .config import outside_git


def json_rows(stream):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError('duplicate JSON key')
            result[key] = value
        return result
    rows = []
    for line in stream:
        if not line.strip():
            continue
        if len(line) > 512 * 1024 or len(rows) >= 10000:
            raise ValueError('input limit')
        row = json.loads(line, object_pairs_hook=pairs,
                         parse_constant=lambda value: (_ for _ in ()).throw(ValueError('invalid JSON')))
        if not isinstance(row, dict):
            raise ValueError('JSON object required')
        rows.append(row)
    return rows


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--directory', required=True, type=Path)
    parser.add_argument('--start', required=True)
    args = parser.parse_args()
    try:
        if (os.environ.get('BRIDGE_MODE', 'DRY_RUN') != 'DRY_RUN'
                or os.environ.get('BRIDGE_UPLOAD_ENABLED', 'false').lower() != 'false'):
            raise ValueError()
        rows = json_rows(sys.stdin)
        directory = outside_git(args.directory)
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        report = run(rows, directory / 'acc005-dry.sqlite',
                     bytes.fromhex(os.environ['BRIDGE_HMAC_HEX']),
                     os.environ['BRIDGE_PORTAL'], os.environ['BRIDGE_MAIN_COUNTER'], args.start)
        print(json.dumps(report))
        return 0
    except Exception:
        print('DRY_RUN_FAILED: check input, configuration and journal', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
