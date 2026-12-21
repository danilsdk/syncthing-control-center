"""Persist resumable uploads for explicitly mounted file gateway folders."""

import sqlalchemy as sa
from alembic import op

revision = "a150_file_gateway"
down_revision = "a130_pause_overrides"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "file_uploads",
        sa.Column("folder_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.String(16), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("filename", sa.String(100), nullable=False),
        sa.Column("temporary_name", sa.String(64), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.CHAR(64), nullable=False),
        sa.Column("binding", sa.CHAR(64), nullable=False),
        sa.Column("data", sa.LargeBinary(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True)),
        sa.PrimaryKeyConstraint("folder_id", "id", name="pk_file_uploads"),
        sa.ForeignKeyConstraint(
            ["folder_id"],
            ["folders.id"],
            name="fk_file_uploads_folder_id_folders",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["app_users.id"],
            name="fk_file_uploads_owner_id_app_users",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint("id ~ '^[0-9a-f]{16}$'", name=op.f("ck_file_uploads_id_format")),
        sa.CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name=op.f("ck_file_uploads_digest_format")),
        sa.CheckConstraint(
            "binding ~ '^[0-9a-f]{64}$'", name=op.f("ck_file_uploads_binding_format")
        ),
        sa.CheckConstraint("size BETWEEN 1 AND 15728640", name=op.f("ck_file_uploads_size_range")),
        sa.CheckConstraint(
            "(published_at IS NULL AND octet_length(data) <= size) OR "
            "(published_at IS NOT NULL AND octet_length(data) = 0)",
            name=op.f("ck_file_uploads_data_state"),
        ),
    )


def downgrade():
    op.drop_table("file_uploads")
