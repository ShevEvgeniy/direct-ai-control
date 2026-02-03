from fastapi import FastAPI, Depends
from sqlalchemy.orm import Session
from datetime import datetime, timedelta, timezone
from .db import get_db
from . import crud, models, schemas

app = FastAPI(title="direct-ai-control API")


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/kpi", response_model=schemas.KpiSnapshotOut | None)
def get_kpi(level: str = "campaign", window: str = "24h", db: Session = Depends(get_db)):
    return crud.get_latest_kpi(db, level, window)


@app.get("/incidents", response_model=list[schemas.IncidentOut])
def get_incidents(db: Session = Depends(get_db)):
    return crud.list_incidents(db)


@app.get("/recommendations", response_model=list[schemas.RecommendationOut])
def get_recommendations(db: Session = Depends(get_db)):
    return crud.list_recommendations(db)


@app.post("/dev/seed")
def dev_seed(db: Session = Depends(get_db)):
    # Only for local development to add a single KPI snapshot.
    now = datetime.now(timezone.utc)
    sample = models.KpiSnapshot(
        ts_start=now - timedelta(hours=24),
        ts_end=now,
        scope_level="campaign",
        scope_ids={"campaign_id": 123},
        segment={},
        metrics={"spend": 120.0, "clicks": 80, "impressions": 2000},
        window="24h",
    )
    db.add(sample)
    db.commit()
    db.refresh(sample)
    return {"id": sample.id}
