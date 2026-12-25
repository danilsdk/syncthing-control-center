"""Durable per-step observations for local folder provisioning."""

import sqlalchemy as sa
from alembic import op

revision = "a290_provisioning"
down_revision = "a230_agent_registry"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "provisioning_attempts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("operation_id", sa.Uuid(), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("node_id", sa.Uuid(), nullable=False),
        sa.Column("folder_id", sa.String(255), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("action", sa.String(16), nullable=False),
        sa.Column("plan_digest", sa.CHAR(64), nullable=False),
        sa.Column("before_json", sa.Text(), nullable=False),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("verified_digest", sa.CHAR(64)),
        sa.Column(
            "started_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("checked_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("operation_id", "sequence"),
        sa.CheckConstraint("sequence > 0 AND position BETWEEN 0 AND 3", name="step_range"),
        sa.CheckConstraint(
            "action IN ('add_device', 'create_folder', 'add_member')", name="action"
        ),
        sa.CheckConstraint(
            "status IN ('started', 'verified', 'unknown', 'rejected', 'changed')", name="status"
        ),
        sa.CheckConstraint(
            "(status = 'verified') = (verified_digest IS NOT NULL)", name="evidence"
        ),
        sa.CheckConstraint("(status = 'started') = (checked_at IS NULL)", name="checked"),
    )


def downgrade():
    op.drop_table("provisioning_attempts")
