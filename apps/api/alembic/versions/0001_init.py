"""init

Revision ID: 0001_init
Revises: 
Create Date: 2026-02-03 00:00:00.000000
"""
from alembic import op
import sqlalchemy as sa

revision = "0001_init"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "kpi_snapshots",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("ts_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ts_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("scope_level", sa.String, nullable=False),
        sa.Column("scope_ids", sa.JSON, nullable=False),
        sa.Column("segment", sa.JSON, nullable=False),
        sa.Column("metrics", sa.JSON, nullable=False),
        sa.Column("window", sa.String, nullable=False, server_default="24h"),
    )

    op.create_table(
        "incidents",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("detector", sa.String, nullable=False),
        sa.Column("severity", sa.String, nullable=False),
        sa.Column("scope_level", sa.String, nullable=False),
        sa.Column("scope_ids", sa.JSON, nullable=False),
        sa.Column("segment", sa.JSON, nullable=False),
        sa.Column("window_current", sa.String, nullable=False),
        sa.Column("window_baseline", sa.String, nullable=False),
        sa.Column("evidence", sa.JSON, nullable=False),
        sa.Column("status", sa.String, nullable=False, server_default="open"),
    )

    op.create_table(
        "recommendations",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("source", sa.String, nullable=False),
        sa.Column("severity", sa.String, nullable=False),
        sa.Column("priority", sa.String, nullable=False),
        sa.Column("scope", sa.JSON, nullable=False),
        sa.Column("kpi_window", sa.JSON, nullable=False),
        sa.Column("payload", sa.JSON, nullable=False),
        sa.Column("status", sa.String, nullable=False, server_default="open"),
    )


def downgrade() -> None:
    op.drop_table("recommendations")
    op.drop_table("incidents")
    op.drop_table("kpi_snapshots")
