"""Store direct transfer metadata and version-scoped device verification."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "a190_direct_files"
down_revision = "a180_device_agent"
branch_labels = None
depends_on = None

TIMESTAMP = sa.DateTime(timezone=True)


def upgrade():
    op.add_column(
        "delivery_versions",
        sa.Column("device_only", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    for name, kind in (
        ("bytes_agent_id", sa.Uuid()),
        ("bytes_check_id", sa.Uuid()),
        ("bytes_lease_until", TIMESTAMP),
        ("bytes_result", sa.Text()),
        ("bytes_checked_at", TIMESTAMP),
        ("bytes_verified_at", TIMESTAMP),
        ("bytes_first_verified_at", TIMESTAMP),
    ):
        op.add_column("delivery_recipients", sa.Column(name, kind))
    op.create_foreign_key(
        op.f("fk_delivery_recipients_bytes_agent_id_device_agents"),
        "delivery_recipients",
        "device_agents",
        ["bytes_agent_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_table(
        "direct_folders",
        sa.Column(
            "folder_id",
            sa.Uuid(),
            sa.ForeignKey("folders.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("device_only", sa.Boolean(), nullable=False),
        sa.Column(
            "source_agent_id", sa.Uuid(), sa.ForeignKey("device_agents.id", ondelete="RESTRICT")
        ),
        sa.Column("members", JSONB(), nullable=False),
        sa.CheckConstraint("revision > 0", name=op.f("ck_direct_folders_positive_revision")),
        sa.CheckConstraint(
            "device_only = (source_agent_id IS NOT NULL)",
            name=op.f("ck_direct_folders_mode_source"),
        ),
    )
    op.create_table(
        "direct_transfers",
        sa.Column("token_digest", sa.CHAR(64), primary_key=True),
        sa.Column(
            "folder_id", sa.Uuid(), sa.ForeignKey("folders.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column(
            "agent_id",
            sa.Uuid(),
            sa.ForeignKey("device_agents.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id", sa.Uuid(), sa.ForeignKey("app_users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("version_id", sa.Uuid(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("origin", sa.String(255), nullable=False),
        sa.Column("method", sa.String(3), nullable=False),
        sa.Column("filename", sa.String(255), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.CHAR(64), nullable=False),
        sa.Column("expires_at", TIMESTAMP, nullable=False),
        sa.CheckConstraint("method IN ('GET', 'PUT')", name=op.f("ck_direct_transfers_method")),
    )
    op.create_index("ix_direct_transfers_expiry", "direct_transfers", ["expires_at"])


def downgrade():
    op.drop_table("direct_transfers")
    op.drop_table("direct_folders")
    op.drop_constraint(
        op.f("fk_delivery_recipients_bytes_agent_id_device_agents"),
        "delivery_recipients",
        type_="foreignkey",
    )
    for name in (
        "bytes_agent_id",
        "bytes_check_id",
        "bytes_lease_until",
        "bytes_result",
        "bytes_checked_at",
        "bytes_verified_at",
        "bytes_first_verified_at",
    ):
        op.drop_column("delivery_recipients", name)
    # Legacy code must not present device-only metadata as a server copy.
    op.execute("DELETE FROM delivery_versions WHERE device_only")
    op.drop_column("delivery_versions", "device_only")
