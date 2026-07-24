"""Esquema inicial: services, deployments, incidents, availability_windows.

Revision ID: 0001
Revises:
Create Date: 2026-07-22
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    service_tier = sa.Enum("CRITICAL", "STANDARD", "EXPERIMENTAL", name="service_tier")
    service_status = sa.Enum("HEALTHY", "DEGRADED", "DOWN", name="service_status")
    deployment_status = sa.Enum(
        "SUCCESS", "FAILED", "ROLLED_BACK", "IN_PROGRESS", name="deployment_status"
    )
    incident_severity = sa.Enum("SEV1", "SEV2", "SEV3", "SEV4", name="incident_severity")
    incident_status = sa.Enum("OPEN", "MITIGATED", "RESOLVED", name="incident_status")

    op.create_table(
        "services",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("team", sa.String(64), nullable=False),
        sa.Column("tier", service_tier, nullable=False),
        sa.Column("description", sa.Text()),
        sa.Column("current_status", service_status, nullable=False,
                  server_default="HEALTHY"),
        sa.Column("dependencies", postgresql.JSONB(), nullable=False,
                  server_default="[]"),
        sa.Column("slo_target", sa.Float(), nullable=False, server_default="99.9"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.CheckConstraint("slo_target > 0 AND slo_target <= 100", name="ck_slo_range"),
    )
    op.create_index("ix_services_team", "services", ["team"])
    op.create_index("ix_services_tier", "services", ["tier"])
    op.create_index("ix_services_current_status", "services", ["current_status"])
    op.create_index("ix_services_team_tier", "services", ["team", "tier"])

    op.create_table(
        "deployments",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("service_id", sa.String(64), nullable=False),
        sa.Column("version", sa.String(64), nullable=False),
        sa.Column("environment", sa.String(32), nullable=False,
                  server_default="production"),
        sa.Column("status", deployment_status, nullable=False),
        sa.Column("initiated_by", sa.String(128), nullable=False),
        sa.Column("commit_sha", sa.String(64)),
        sa.Column("duration_seconds", sa.Integer()),
        sa.Column("deployed_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.Column("idempotency_key", sa.String(128)),
        sa.ForeignKeyConstraint(["service_id"], ["services.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("idempotency_key", name="uq_deployments_idempotency"),
        sa.UniqueConstraint("service_id", "commit_sha", "environment",
                            name="uq_deployments_natural"),
        sa.CheckConstraint("duration_seconds IS NULL OR duration_seconds >= 0",
                           name="ck_deploy_duration"),
    )
    op.create_index("ix_deployments_service_time", "deployments",
                    ["service_id", "deployed_at"])
    op.create_index("ix_deployments_time", "deployments", ["deployed_at"])

    op.create_table(
        "incidents",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("service_id", sa.String(64), nullable=False),
        sa.Column("title", sa.String(256), nullable=False),
        sa.Column("description", sa.Text()),
        sa.Column("severity", incident_severity, nullable=False),
        sa.Column("status", incident_status, nullable=False, server_default="OPEN"),
        sa.Column("source", sa.String(64), nullable=False, server_default="manual"),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("mitigated_at", sa.DateTime(timezone=True)),
        sa.Column("resolved_at", sa.DateTime(timezone=True)),
        sa.Column("related_deployment_id", sa.String(64)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.Column("idempotency_key", sa.String(128)),
        sa.ForeignKeyConstraint(["service_id"], ["services.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["related_deployment_id"], ["deployments.id"],
                                ondelete="SET NULL"),
        sa.UniqueConstraint("idempotency_key", name="uq_incidents_idempotency"),
        sa.CheckConstraint("resolved_at IS NULL OR resolved_at >= started_at",
                           name="ck_incident_resolution_order"),
    )
    op.create_index("ix_incidents_service_time", "incidents",
                    ["service_id", "started_at"])
    op.create_index("ix_incidents_open", "incidents", ["service_id", "status"])
    op.create_index("ix_incidents_time", "incidents", ["started_at"])
    op.create_index("ix_incidents_severity", "incidents", ["severity"])
    op.create_index("ix_incidents_status", "incidents", ["status"])

    op.create_table(
        "availability_windows",
        sa.Column("service_id", sa.String(64), nullable=False),
        sa.Column("window_date", sa.Date(), nullable=False),
        sa.Column("uptime_percentage", sa.Float(), nullable=False),
        sa.Column("downtime_seconds", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("incident_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("deployment_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("service_id", "window_date"),
        sa.ForeignKeyConstraint(["service_id"], ["services.id"], ondelete="CASCADE"),
        sa.CheckConstraint("uptime_percentage >= 0 AND uptime_percentage <= 100",
                           name="ck_uptime_range"),
    )
    op.create_index("ix_availability_date", "availability_windows", ["window_date"])


def downgrade() -> None:
    op.drop_table("availability_windows")
    op.drop_table("incidents")
    op.drop_table("deployments")
    op.drop_table("services")
    for enum_name in (
        "incident_status", "incident_severity", "deployment_status",
        "service_status", "service_tier",
    ):
        op.execute(f"DROP TYPE IF EXISTS {enum_name}")
