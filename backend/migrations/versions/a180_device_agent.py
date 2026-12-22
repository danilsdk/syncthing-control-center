"""Add device agent enrollment, last observation and durable command claims."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "a180_device_agent"
down_revision = "a170_folder_access"
branch_labels = None
depends_on = None


def upgrade():
    timestamp = sa.DateTime(timezone=True)
    op.create_table(
        "device_agents",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("device_id", sa.String(63), nullable=False),
        sa.Column("display_name", sa.String(80), nullable=False),
        sa.Column("folders", JSONB(), nullable=False),
        sa.Column("invitation_digest", sa.CHAR(64), nullable=False),
        sa.Column("credential_digest", sa.CHAR(64), unique=True),
        sa.Column("created_at", timestamp, nullable=False),
        sa.Column("expires_at", timestamp, nullable=False),
        sa.Column("confirmed_at", timestamp),
        sa.Column("revoked_at", timestamp),
        sa.Column("last_contact_at", timestamp),
        sa.Column("last_observed_at", timestamp),
        sa.Column("observation", JSONB(none_as_null=True)),
        sa.Column("error", sa.Text()),
        sa.Column("version", sa.String(14)),
        sa.CheckConstraint(
            "confirmed_at IS NULL OR credential_digest IS NOT NULL",
            name=op.f("ck_device_agents_confirmed_claim"),
        ),
    )
    op.create_index(
        "uq_device_agents_live_device",
        "device_agents",
        ["device_id"],
        unique=True,
        postgresql_where=sa.text("revoked_at IS NULL"),
    )
    op.create_table(
        "device_agent_commands",
        sa.Column(
            "agent_id",
            sa.Uuid(),
            sa.ForeignKey("device_agents.id", ondelete="RESTRICT"),
            primary_key=True,
        ),
        sa.Column("command_id", sa.Uuid(), primary_key=True),
        sa.Column("folder_id", sa.String(255), nullable=False),
        sa.Column("paused", sa.Boolean(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("created_at", timestamp, nullable=False),
        sa.Column("expires_at", timestamp, nullable=False),
        sa.Column("started_at", timestamp),
        sa.Column("lease_until", timestamp),
        sa.Column("finished_at", timestamp),
        sa.Column("observed_paused", sa.Boolean()),
        sa.CheckConstraint(
            "status IN ('pending', 'started', 'applied', 'unchanged', 'rejected', "
            "'unknown', 'expired', 'revoked')",
            name=op.f("ck_device_agent_commands_valid_status"),
        ),
        sa.CheckConstraint(
            "(status IN ('applied', 'unchanged')) = (observed_paused IS NOT NULL) "
            "AND (observed_paused IS NULL OR observed_paused = paused)",
            name=op.f("ck_device_agent_commands_verified_result"),
        ),
    )
    op.create_index(
        "uq_device_agent_commands_active",
        "device_agent_commands",
        ["agent_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('pending', 'started')"),
    )


def downgrade():
    op.drop_table("device_agent_commands")
    op.drop_table("device_agents")
