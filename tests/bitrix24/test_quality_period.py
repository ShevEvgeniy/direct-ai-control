from datetime import datetime, timezone
import pytest

from packages.connectors.bitrix24.config import ConfigError
from packages.connectors.bitrix24.quality_period import Period


def test_fixed_moscow_bounds_and_four_weeks():
    period = Period.build('2026-11-17', '2026-12-14', 'Europe/Moscow')
    assert period.start.isoformat() == '2026-11-17T00:00:00+03:00'
    assert period.end.isoformat() == '2026-12-15T00:00:00+03:00'
    assert [w['calendar_days'] for w in period.weeks()] == [7, 7, 7, 7]
    assert period.week_for('2026-11-23T23:59:59+03:00') == 'W1'
    assert period.week_for('2026-11-24T00:00:00+03:00') == 'W2'
    assert period.week_for('2026-12-15T00:00:00+03:00') == 'OUTSIDE_PERIOD'


def test_last_28_full_local_days_excludes_today():
    now = datetime(2026, 12, 14, 22, 30, tzinfo=timezone.utc)  # December 15 in Moscow
    period = Period.build(now=now)
    assert period.as_dict()['date_from'] == '2026-11-17'
    assert period.as_dict()['date_to'] == '2026-12-14'


def test_dst_calendar_weeks_are_not_fixed_utc_hours():
    period = Period.build('2026-10-20', '2026-11-16', 'Europe/Berlin')
    assert period.start.utcoffset().total_seconds() == 7200
    assert period.end.utcoffset().total_seconds() == 3600
    assert len(period.weeks()) == 4


@pytest.mark.parametrize('first,last,zone', [
    ('2026-12-15', '2026-11-17', 'Europe/Moscow'),
    ('2026-11-17', None, 'Europe/Moscow'),
    ('2026-11-17', '2026-12-14', 'Invalid/Zone'),
    ('not-a-date', '2026-12-14', 'Europe/Moscow')])
def test_bad_period_is_safe(first, last, zone):
    with pytest.raises(ConfigError, match='^INVALID_PERIOD_OR_TIMEZONE$'):
        Period.build(first, last, zone)
