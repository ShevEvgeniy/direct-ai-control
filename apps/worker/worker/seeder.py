from datetime import datetime, timedelta, timezone
import random
from sqlalchemy.orm import Session
from .settings import settings
from . import models


WINDOW_CURRENT = "24h"
WINDOW_BASELINE = "7d_same_hours"


def seed_kpi_snapshots(db: Session) -> None:
    now = datetime.now(timezone.utc)
    ts_start = now - timedelta(hours=24)

    # Baseline (stable)
    baseline_spend = random.uniform(40, 80)
    baseline_clicks = random.randint(40, 120)

    # Current (occasionally higher)
    spike_factor = random.choice([1.0, 1.1, 1.2, 1.7, 2.3])
    current_spend = baseline_spend * spike_factor
    current_clicks = int(baseline_clicks * spike_factor)

    scope_ids = {"campaign_id": settings.seed_scope_id}
    segment = {}

    baseline = models.KpiSnapshot(
        ts_start=ts_start,
        ts_end=now,
        scope_level=settings.seed_scope_level,
        scope_ids=scope_ids,
        segment=segment,
        metrics={"spend": baseline_spend, "clicks": baseline_clicks},
        window=WINDOW_BASELINE,
    )

    current = models.KpiSnapshot(
        ts_start=ts_start,
        ts_end=now,
        scope_level=settings.seed_scope_level,
        scope_ids=scope_ids,
        segment=segment,
        metrics={"spend": current_spend, "clicks": current_clicks},
        window=WINDOW_CURRENT,
    )

    db.add_all([baseline, current])
    db.commit()
