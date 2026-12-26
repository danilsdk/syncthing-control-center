"""Keep a bounded snapshot per approved agent and direct folder."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "a240_local_inventory"
down_revision = "a290_provisioning"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "device_inventories",
        sa.Column(
            "folder_id",
            sa.Uuid(),
            sa.ForeignKey("direct_folders.folder_id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "agent_id",
            sa.Uuid(),
            sa.ForeignKey("device_agents.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("request_id", sa.Uuid()),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True)),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("files", JSONB(), nullable=False),
    )


def downgrade():
    op.drop_table("device_inventories")
