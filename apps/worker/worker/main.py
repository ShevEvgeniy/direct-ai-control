import time
from sqlalchemy import select
from sqlalchemy.orm import Session
import schedule

from . import models
from .db import get_db
from .detectors.spend_spike import SpendSpikeDetector
from .seeder import seed_kpi_snapshots, WINDOW_BASELINE, WINDOW_CURRENT
from .recommender import create_recommendation
from .notifier import send_telegram


def detect_and_recommend(db: Session) -> None:
    detector = SpendSpikeDetector()

    # Find latest current + baseline snapshots for each scope.
    current_stmt = (
        select(models.KpiSnapshot)
        .where(models.KpiSnapshot.window == WINDOW_CURRENT)
        .order_by(models.KpiSnapshot.ts_end.desc())
        .limit(1)
    )
    baseline_stmt = (
        select(models.KpiSnapshot)
        .where(models.KpiSnapshot.window == WINDOW_BASELINE)
        .order_by(models.KpiSnapshot.ts_end.desc())
        .limit(1)
    )

    current = db.execute(current_stmt).scalars().first()
    baseline = db.execute(baseline_stmt).scalars().first()

    if not current or not baseline:
        print("[worker] missing snapshots; skipping detector")
        return

    result = detector.evaluate(current.metrics, baseline.metrics)
    if not result.is_incident:
        print(f"[worker] detector: {result.reason}")
        return

    incident = models.Incident(
        detector="spend_spike",
        severity=result.severity or "WARN",
        scope_level=current.scope_level,
        scope_ids=current.scope_ids,
        segment=current.segment,
        window_current=WINDOW_CURRENT,
        window_baseline=WINDOW_BASELINE,
        evidence=result.evidence,
        status="open",
    )
    db.add(incident)
    db.commit()
    db.refresh(incident)

    create_recommendation(db, incident)

    send_telegram(
        f"[{incident.severity}] Spend spike for {incident.scope_level} {incident.scope_ids}"
    )


def job_tick() -> None:
    db = next(get_db())
    try:
        seed_kpi_snapshots(db)
        detect_and_recommend(db)
    finally:
        db.close()


if __name__ == "__main__":
    print("[worker] starting scheduler (15m)")
    job_tick()
    schedule.every(15).minutes.do(job_tick)

    while True:
        schedule.run_pending()
        time.sleep(2)
