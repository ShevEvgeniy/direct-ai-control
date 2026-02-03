from sqlalchemy.orm import Session
from sqlalchemy import select
from . import models


def list_incidents(db: Session):
    stmt = select(models.Incident).order_by(models.Incident.created_at.desc())
    return db.execute(stmt).scalars().all()


def list_recommendations(db: Session):
    stmt = select(models.Recommendation).order_by(models.Recommendation.created_at.desc())
    return db.execute(stmt).scalars().all()


def get_latest_kpi(db: Session, level: str, window: str):
    stmt = (
        select(models.KpiSnapshot)
        .where(models.KpiSnapshot.scope_level == level)
        .where(models.KpiSnapshot.window == window)
        .order_by(models.KpiSnapshot.ts_end.desc())
        .limit(1)
    )
    return db.execute(stmt).scalars().first()
