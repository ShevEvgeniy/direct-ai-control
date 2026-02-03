from sqlalchemy.orm import Session
from . import models


def create_recommendation(db: Session, incident: models.Incident) -> None:
    priority = "high" if incident.severity == "CRIT" else "medium"
    rec = models.Recommendation(
        source="detector_spend_spike",
        severity=incident.severity,
        priority=priority,
        scope={"level": incident.scope_level, "ids": incident.scope_ids},
        kpi_window={"current": incident.window_current, "baseline": incident.window_baseline},
        payload={
            "message": "Spend spike detected. Review budgets and targeting.",
            "incident_id": incident.id,
        },
        status="open",
    )
    db.add(rec)
    db.commit()
