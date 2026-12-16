"""Foreground entry point; no upload transport or scheduler."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from packages.bridge.dry_run import main

if __name__ == '__main__':
    sys.exit(main())
