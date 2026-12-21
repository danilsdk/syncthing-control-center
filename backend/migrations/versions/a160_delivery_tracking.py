"""Persist versions and recipient evidence for configured file deliveries."""

import sqlalchemy as sa
from alembic import op

revision = "a160_delivery_tracking"
down_revision = "a150_file_gateway"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "delivery_versions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("folder_id", sa.Uuid(), nullable=False),
        sa.Column("binding", sa.CHAR(64), nullable=False),
        sa.Column("previous_id", sa.Uuid()),
        sa.Column("filename", sa.String(255), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.CHAR(64), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("upload_id", sa.String(16)),
        sa.Column("discovered_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True)),
        sa.Column("checked_at", sa.DateTime(timezone=True)),
        sa.Column("deadline_at", sa.DateTime(timezone=True)),
        sa.Column("required_evidence", sa.Text(), nullable=False, server_default="syncthing"),
        sa.PrimaryKeyConstraint("id", name="pk_delivery_versions"),
        sa.ForeignKeyConstraint(
            ["folder_id"],
            ["folders.id"],
            name="fk_delivery_versions_folder_id_folders",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["previous_id"],
            ["delivery_versions.id"],
            name="fk_delivery_versions_previous_id_delivery_versions",
            ondelete="SET NULL",
        ),
        sa.UniqueConstraint("folder_id", "upload_id", name="uq_delivery_versions_folder_id"),
        sa.CheckConstraint(
            "binding ~ '^[0-9a-f]{64}$'", name=op.f("ck_delivery_versions_binding_format")
        ),
        sa.CheckConstraint(
            "sha256 ~ '^[0-9a-f]{64}$'", name=op.f("ck_delivery_versions_digest_format")
        ),
        sa.CheckConstraint(
            "size BETWEEN 1 AND 15728640", name=op.f("ck_delivery_versions_size_range")
        ),
        sa.CheckConstraint(
            "source IN ('web', 'local')", name=op.f("ck_delivery_versions_source_kind")
        ),
        sa.CheckConstraint(
            "(source = 'web') = (upload_id IS NOT NULL)",
            name=op.f("ck_delivery_versions_web_receipt"),
        ),
        sa.CheckConstraint(
            "required_evidence IN ('syncthing', 'device_bytes')",
            name=op.f("ck_delivery_versions_evidence_kind"),
        ),
        sa.CheckConstraint("ended_at >= discovered_at", name=op.f("ck_delivery_versions_end_time")),
    )
    op.create_index(
        "uq_delivery_versions_current_name",
        "delivery_versions",
        ["folder_id", "binding", "filename"],
        unique=True,
        postgresql_where=sa.text("ended_at IS NULL"),
    )
    op.create_index(
        "ix_delivery_versions_history", "delivery_versions", ["folder_id", "discovered_at", "id"]
    )
    op.create_table(
        "delivery_recipients",
        sa.Column("version_id", sa.Uuid(), nullable=False),
        sa.Column("device_id", sa.String(63), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("required", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("confirmed_at", sa.DateTime(timezone=True)),
        sa.PrimaryKeyConstraint("version_id", "device_id", name="pk_delivery_recipients"),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["delivery_versions.id"],
            name="fk_delivery_recipients_version_id_delivery_versions",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "state IN ('waiting','available','paused','offline','stale')",
            name=op.f("ck_delivery_recipients_status"),
        ),
        sa.CheckConstraint(
            "confirmed_at <= observed_at",
            name=op.f("ck_delivery_recipients_observation_time"),
        ),
        sa.CheckConstraint(
            "state <> 'available' OR confirmed_at IS NOT NULL",
            name=op.f("ck_delivery_recipients_confirmation"),
        ),
    )


def downgrade():
    op.drop_table("delivery_recipients")
    op.drop_table("delivery_versions")
