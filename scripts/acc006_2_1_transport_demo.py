"""Run the offline synthetic transport demo. Never loads working configuration."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from packages.bridge.delivery_demo import run_demo


if __name__ == '__main__':
    print(json.dumps(run_demo(), indent=2, sort_keys=True))
