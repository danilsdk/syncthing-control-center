"""Versioned rules applied when an agent or browser publishes a file."""

import sqlalchemy as sa
from alembic import op

revision = "a250_delivery_goals"
down_revision = "a240_local_inventory"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "direct_goal_rules",
        sa.Column(
            "folder_id",
            sa.Uuid(),
            sa.ForeignKey("direct_folders.folder_id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("revision", sa.Integer(), primary_key=True),
        sa.Column("storage_revision", sa.Integer(), nullable=False),
        sa.Column("required_device_ids", sa.ARRAY(sa.String(63)), nullable=False),
        sa.Column("minutes", sa.Integer()),
        sa.Column("author_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("revision > 0 AND storage_revision > 0", name="revisions"),
        sa.CheckConstraint("minutes BETWEEN 1 AND 43200", name="minutes"),
    )
    op.add_column("delivery_versions", sa.Column("goal_revision", sa.Integer()))


def downgrade():
    op.drop_column("delivery_versions", "goal_revision")
    op.drop_table("direct_goal_rules")
