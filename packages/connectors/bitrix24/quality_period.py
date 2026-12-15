"""Calendar boundaries. date_to is an inclusive local date, never an instant."""
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .config import ConfigError


@dataclass(frozen=True)
class Period:
    start: datetime
    end: datetime
    timezone_name: str

    @classmethod
    def build(cls, date_from=None, date_to=None, timezone_name='Europe/Moscow', now=None):
        try:
            zone = ZoneInfo(timezone_name)
            if now is not None and now.utcoffset() is None:
                raise ValueError
            if bool(date_from) != bool(date_to):
                raise ValueError
            if date_from:
                first, last = date.fromisoformat(date_from), date.fromisoformat(date_to)
            else:
                today = (now or datetime.now(timezone.utc)).astimezone(zone).date()
                first, last = today - timedelta(days=28), today - timedelta(days=1)
            days = (last - first).days + 1
            if not 1 <= days <= 366:
                raise ValueError
            return cls(datetime.combine(first, time.min, zone),
                       datetime.combine(last + timedelta(days=1), time.min, zone), timezone_name)
        except (ValueError, TypeError, ZoneInfoNotFoundError):
            raise ConfigError('INVALID_PERIOD_OR_TIMEZONE') from None

    def weeks(self):
        result = []
        first = self.start
        while first < self.end:
            end = min(first + timedelta(days=7), self.end)
            result.append({'week': f'W{len(result) + 1}', 'start': first.isoformat(),
                           'end_exclusive': end.isoformat(),
                           'calendar_days': (end.date() - first.date()).days})
            first = end
        return result

    def week_for(self, value):
        stamp = parse_time(value)
        if stamp is None:
            return 'UNKNOWN_DATE'
        if not self.start <= stamp < self.end:
            return 'OUTSIDE_PERIOD'
        offset = (stamp.astimezone(self.start.tzinfo).date() - self.start.date()).days
        return f'W{offset // 7 + 1}'

    def as_dict(self):
        return {'date_from': self.start.date().isoformat(),
                'date_to': (self.end.date() - timedelta(days=1)).isoformat(),
                'start_inclusive': self.start.isoformat(), 'end_exclusive': self.end.isoformat(),
                'timezone': self.timezone_name, 'weeks': self.weeks()}

    def crm_filter(self):
        return {'>=DATE_CREATE': self.start.isoformat(), '<DATE_CREATE': self.end.isoformat()}


def parse_time(value):
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return stamp if stamp.utcoffset() is not None else None
    except ValueError:
        return None
