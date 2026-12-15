"""Local configuration; credentials are excluded from representations."""
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path('C:/DirectAI_Data')
TEMPLATE = '''BITRIX24_WEBHOOK_URL=
BITRIX24_READ_ONLY=true
BITRIX24_TIMEOUT_SECONDS=30
BITRIX24_MAX_RETRIES=3
BITRIX24_LOOKBACK_DAYS=30
BITRIX24_MAX_RECORDS=5000
BITRIX24_ENABLED=false
'''

class ConfigError(ValueError):
    pass

@dataclass(frozen=True)
class Config:
    webhook: str = field(default='', repr=False)
    enabled: bool = False
    timeout: int = 30
    retries: int = 3
    lookback: int = 30
    max_records: int = 5000

    def __post_init__(self):
        if self.webhook and not re.fullmatch(
            r'https://bitrix\.vztm\.ru/rest/[0-9]+/[A-Za-z0-9_-]+/', self.webhook
        ):
            raise ConfigError('INVALID_WEBHOOK')
        for value, minimum, ceiling in ((self.timeout, 1, 120), (self.retries, 0, 5),
                                        (self.lookback, 1, 365), (self.max_records, 1, 5000)):
            if not isinstance(value, int) or not minimum <= value <= ceiling:
                raise ConfigError('INVALID_LIMIT')

def load_config(path=ROOT / 'config/.env', environ=None):
    values = {}
    if Path(path).exists():
        for line in Path(path).read_text(encoding='utf-8-sig').splitlines():
            line = line.strip()
            if line and not line.startswith('#'):
                key, sep, value = line.partition('=')
                if not sep:
                    raise ConfigError('INVALID_CONFIG')
                values[key.strip()] = value.strip().strip('\"\'')
    values.update(os.environ if environ is None else environ)
    def boolean(key, default):
        value = values.get(key, default).lower()
        if value not in ('true', 'false'):
            raise ConfigError('INVALID_BOOLEAN')
        return value == 'true'
    if not boolean('BITRIX24_READ_ONLY', 'true'):
        raise ConfigError('READ_ONLY_REQUIRED')
    try:
        return Config(webhook=values.get('BITRIX24_WEBHOOK_URL', ''),
                      enabled=boolean('BITRIX24_ENABLED', 'false'),
                      timeout=int(values.get('BITRIX24_TIMEOUT_SECONDS', '30')),
                      retries=int(values.get('BITRIX24_MAX_RETRIES', '3')),
                      lookback=int(values.get('BITRIX24_LOOKBACK_DAYS', '30')),
                      max_records=int(values.get('BITRIX24_MAX_RECORDS', '5000')))
    except ValueError:
        raise ConfigError('INVALID_CONFIG') from None

def initialize(root=ROOT):
    for folder in ('config', 'database', 'logs', 'exports', 'reports'):
        (root / folder).mkdir(parents=True, exist_ok=True)
    try:
        with (root / 'config/.env').open('x', encoding='utf-8') as stream:
            stream.write(TEMPLATE)
    except FileExistsError:
        pass
