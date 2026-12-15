"""Run from any working directory with the existing Python interpreter."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from packages.connectors.bitrix24.diagnostics import run

if __name__ == '__main__':
    try:
        print(run())
    except Exception:
        print('DIAGNOSTICS_FAILED: подробности исключения скрыты для защиты данных.')
        sys.exit(1)
