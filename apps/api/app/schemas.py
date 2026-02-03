from pydantic import BaseModel
from datetime import datetime
from typing import Any, Dict


class KpiSnapshotOut(BaseModel):
    id: int
    ts_start: datetime
    ts_end: datetime
    scope_level: str
    scope_ids: Dict[str, Any]
    segment: Dict[str, Any]
    metrics: Dict[str, Any]
    window: str


class IncidentOut(BaseModel):
    id: int
    created_at: datetime
    detector: str
    severity: str
    scope_level: str
    scope_ids: Dict[str, Any]
    segment: Dict[str, Any]
    window_current: str
    window_baseline: str
    evidence: Dict[str, Any]
    status: str


class RecommendationOut(BaseModel):
    id: int
    created_at: datetime
    source: str
    severity: str
    priority: str
    scope: Dict[str, Any]
    kpi_window: Dict[str, Any]
    payload: Dict[str, Any]
    status: str
