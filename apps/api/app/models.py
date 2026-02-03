from sqlalchemy import Column, Integer, String, DateTime, JSON
from sqlalchemy.orm import declarative_base
from sqlalchemy.sql import func

Base = declarative_base()


class KpiSnapshot(Base):
    __tablename__ = "kpi_snapshots"

    id = Column(Integer, primary_key=True)
    ts_start = Column(DateTime(timezone=True), nullable=False)
    ts_end = Column(DateTime(timezone=True), nullable=False)
    scope_level = Column(String, nullable=False)
    scope_ids = Column(JSON, nullable=False)
    segment = Column(JSON, nullable=False)
    metrics = Column(JSON, nullable=False)
    window = Column(String, nullable=False, default="24h")


class Incident(Base):
    __tablename__ = "incidents"

    id = Column(Integer, primary_key=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    detector = Column(String, nullable=False)
    severity = Column(String, nullable=False)
    scope_level = Column(String, nullable=False)
    scope_ids = Column(JSON, nullable=False)
    segment = Column(JSON, nullable=False)
    window_current = Column(String, nullable=False)
    window_baseline = Column(String, nullable=False)
    evidence = Column(JSON, nullable=False)
    status = Column(String, nullable=False, default="open")


class Recommendation(Base):
    __tablename__ = "recommendations"

    id = Column(Integer, primary_key=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    source = Column(String, nullable=False)
    severity = Column(String, nullable=False)
    priority = Column(String, nullable=False)
    scope = Column(JSON, nullable=False)
    kpi_window = Column(JSON, nullable=False)
    payload = Column(JSON, nullable=False)
    status = Column(String, nullable=False, default="open")
