"""Private DRY_RUN configuration. Never includes credentials in representations."""
import os
import re
import secrets
from dataclasses import dataclass, field
from pathlib import Path

from .core import BridgeError, TARGET


def outside_git(path):
    path = Path(path).resolve()
    if any((parent / '.git').exists() for parent in (path, *path.parents)):
        raise BridgeError('PRIVATE_PATH_INSIDE_GIT')
    return path


def read_env(path):
    values = {}
    if Path(path).is_file():
        for line in Path(path).read_text(encoding='utf-8-sig').splitlines():
            line = line.strip()
            if line and not line.startswith('#'):
                key, sep, value = line.partition('=')
                if not sep or key.strip() in values:
                    raise BridgeError('INVALID_PRIVATE_CONFIGURATION')
                values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def ensure_local_config(path, defaults, journal_directory):
    """Create once; do not rotate a missing/malformed key when any journal exists."""
    path = outside_git(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = path.with_name(path.name + '.init-lock')
    try:
        descriptor = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise BridgeError('CONFIG_INITIALIZATION_IN_PROGRESS') from None
    try:
        os.close(descriptor)
        return _ensure_local_config(path, defaults, journal_directory)
    finally:
        lock.unlink()


def _ensure_local_config(path, defaults, journal_directory):
    directory = outside_git(journal_directory)
    existing = read_env(path)
    if existing.get('BRIDGE_HMAC_HEX'):
        return False
    if directory.exists() and any(p.stat().st_size for p in directory.rglob('*.sqlite')):
        raise BridgeError('HMAC_MISSING_WITH_EXISTING_JOURNAL')
    if 'BRIDGE_HMAC_HEX' in existing:
        raise BridgeError('INVALID_HMAC_CONFIGURATION')
    secret = secrets.token_hex(32)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        # Only add an absent key; do not rewrite the user's other settings.
        with path.open('a', encoding='utf-8') as stream:
            stream.write('\nBRIDGE_HMAC_HEX=' + secret + '\n')
    else:
        values = dict(defaults, BRIDGE_HMAC_HEX=secret)
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
            stream.write(''.join(str(k) + '=' + str(v) + '\n' for k, v in values.items()))
    return True


@dataclass(frozen=True)
class Settings:
    secret: bytes = field(repr=False)
    main_counter: str
    control_counter: str
    main_site: str
    portal: str
    timezone: str
    target: str = TARGET
    interval_minutes: int = 60
    lookback_hours: int = 48
    max_visit_age_days: int = 20
    mik_categories: frozenset = frozenset()
    demo_categories: frozenset = frozenset()
    mik_utm: frozenset = frozenset()
    excluded_utm: frozenset = frozenset()

    @classmethod
    def load(cls, path, environ=None):
        values = read_env(outside_git(path))
        values.update({k: v for k, v in (os.environ if environ is None else environ).items()
                       if k.startswith('BRIDGE_')})
        try:
            if (values.get('BRIDGE_MODE') != 'DRY_RUN'
                    or values.get('BRIDGE_ENABLED', '').lower() != 'true'
                    or values.get('BRIDGE_UPLOAD_ENABLED', '').lower() != 'false'):
                raise ValueError()
            hexkey = values['BRIDGE_HMAC_HEX']
            if not re.fullmatch('[a-fA-F0-9]{64}', hexkey):
                raise ValueError()
            main, control = values['BRIDGE_MAIN_COUNTER'], values['BRIDGE_CONTROL_COUNTER']
            if (not re.fullmatch('[1-9][0-9]*', main) or not re.fullmatch('[1-9][0-9]*', control)
                    or main == control):
                raise ValueError()
            portal, site = values['BRIDGE_PORTAL'], values['BRIDGE_MAIN_SITE']
            if not all(re.fullmatch(r'[a-z0-9.-]+', v) for v in (portal, site)):
                raise ValueError()
            if values['BRIDGE_TIMEZONE'] != 'Europe/Moscow' or values['BRIDGE_TARGET'] != TARGET:
                raise ValueError()
            interval, lookback, age = [int(values[k]) for k in (
                'BRIDGE_INTERVAL_MINUTES', 'BRIDGE_LOOKBACK_HOURS', 'BRIDGE_MAX_VISIT_AGE_DAYS')]
            if not 1 <= interval <= 1440 or not 1 <= lookback <= 168 or not 1 <= age <= 20:
                raise ValueError()
            categories, demo, sources, excluded = [frozenset(
                x.strip() for x in values[k].split(',') if x.strip()) for k in (
                    'BRIDGE_MIK_CATEGORY_IDS', 'BRIDGE_DEMO_CATEGORY_IDS',
                    'BRIDGE_MIK_UTM_SOURCES', 'BRIDGE_EXCLUDED_UTM_SOURCES')]
            if (not categories or not sources or categories & {'0', '10'}
                    or categories & demo or sources & excluded
                    or any(not re.fullmatch('[0-9]+', x) for x in categories | demo)):
                raise ValueError()
            return cls(bytes.fromhex(hexkey), main, control, site, portal,
                       values['BRIDGE_TIMEZONE'], TARGET, interval, lookback, age,
                       categories, demo, sources, excluded)
        except (ValueError, KeyError, TypeError):
            raise BridgeError('INVALID_PRIVATE_CONFIGURATION') from None

    def summary(self):
        return {'mode': 'DRY_RUN', 'enabled': True, 'upload_enabled': False,
                'hmac_configured': True, 'main_counter': self.main_counter,
                'control_counter': self.control_counter, 'timezone': self.timezone,
                'interval_minutes': self.interval_minutes, 'lookback_hours': self.lookback_hours,
                'max_visit_age_days': self.max_visit_age_days}

