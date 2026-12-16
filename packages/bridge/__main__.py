"""Read ephemeral JSON lines on stdin. No output of individual records."""
import argparse
import json
import os
from pathlib import Path
import sys
from .core import run

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--directory', required=True, type=Path)
    parser.add_argument('--start', required=True)
    args = parser.parse_args()
    try:
        directory = args.directory.resolve()
        if any((p / '.git').exists() for p in (directory, *directory.parents)):
            raise ValueError()
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        report = run((json.loads(line) for line in sys.stdin if line.strip()),
                     directory / 'acc005-dry.sqlite', bytes.fromhex(os.environ['BRIDGE_HMAC_HEX']),
                     os.environ['BRIDGE_PORTAL'], os.environ['BRIDGE_MAIN_COUNTER'], args.start)
        print(json.dumps(report))
        return 0
    except Exception:
        print('DRY_RUN_FAILED: check input, configuration and journal', file=sys.stderr)
        return 1

if __name__ == '__main__':
    sys.exit(main())
