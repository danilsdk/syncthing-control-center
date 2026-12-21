"""Preserve the A2 administrator and add scoped access, audit and notifications."""

import sqlalchemy as sa
from alembic import op

revision = "a170_folder_access"
down_revision = "a160_delivery_tracking"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "app_users", sa.Column("role", sa.String(16), nullable=False, server_default="operator")
    )
    # A2 only treated a single existing account as the administrator.
    op.execute(
        "UPDATE app_users SET role = 'administrator' WHERE (SELECT count(*) FROM app_users) = 1"
    )
    op.create_check_constraint(
        op.f("ck_app_users_role"), "app_users", "role IN ('administrator','operator')"
    )
    op.create_index(
        "uq_app_users_single_administrator",
        "app_users",
        ["role"],
        unique=True,
        postgresql_where=sa.text("role = 'administrator'"),
    )
    op.create_table(
        "folder_grants",
        sa.Column(
            "user_id",
            sa.Uuid(),
            sa.ForeignKey("app_users.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "folder_id",
            sa.Uuid(),
            sa.ForeignKey("folders.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("view_status", sa.Boolean(), nullable=False),
        sa.Column("read_files", sa.Boolean(), nullable=False),
        sa.Column("upload_files", sa.Boolean(), nullable=False),
        sa.Column("manage_folder", sa.Boolean(), nullable=False),
    )
    op.create_table(
        "access_audit",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("actor_id", sa.Uuid(), nullable=False),
        sa.Column("action", sa.String(32), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("object_id", sa.Uuid(), nullable=False),
        sa.Column("subject_id", sa.Uuid()),
        sa.Column("result", sa.String(12), nullable=False),
        sa.CheckConstraint(
            "result IN ('succeeded','denied','failed')", name=op.f("ck_access_audit_result")
        ),
    )
    op.create_index("ix_access_audit_time", "access_audit", ["occurred_at", "id"])
    op.create_table(
        "notification_preferences",
        sa.Column(
            "user_id",
            sa.Uuid(),
            sa.ForeignKey("app_users.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "folder_id",
            sa.Uuid(),
            sa.ForeignKey("folders.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("delay_seconds", sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "delay_seconds BETWEEN 60 AND 86400",
            name=op.f("ck_notification_preferences_delay_range"),
        ),
    )
    op.create_table(
        "notification_deliveries",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "user_id", sa.Uuid(), sa.ForeignKey("app_users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column(
            "folder_id", sa.Uuid(), sa.ForeignKey("folders.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("event_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("state", sa.String(12), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("user_id", "folder_id", "kind", "event_id"),
        sa.CheckConstraint(
            "kind IN ('test','delivery_delayed','delivery_recovered')",
            name=op.f("ck_notification_deliveries_kind"),
        ),
        sa.CheckConstraint(
            "state IN ('pending','sent','cancelled','failed')",
            name=op.f("ck_notification_deliveries_state"),
        ),
        sa.CheckConstraint(
            "attempts >= 0", name=op.f("ck_notification_deliveries_attempts_nonnegative")
        ),
    )
    op.create_index(
        "ix_notification_deliveries_due",
        "notification_deliveries",
        ["next_attempt_at", "id"],
        postgresql_where=sa.text("state = 'pending'"),
    )


def downgrade():
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM app_users WHERE role = 'operator')
               AND (
                   (SELECT count(*) FROM app_users) > 1
                   OR EXISTS (SELECT 1 FROM folder_grants)
                   OR EXISTS (SELECT 1 FROM notification_preferences)
               )
            THEN
                RAISE EXCEPTION 'A17 downgrade would discard operator access or block A2 login';
            END IF;
        END $$;
    """)
    # A2 would authenticate a lone active account as the administrator.
    op.execute("UPDATE app_users SET is_active = false WHERE role = 'operator' AND is_active")
    op.drop_table("notification_deliveries")
    op.drop_table("notification_preferences")
    op.drop_table("access_audit")
    op.drop_table("folder_grants")
    op.drop_index("uq_app_users_single_administrator", table_name="app_users")
    op.drop_constraint(op.f("ck_app_users_role"), "app_users", type_="check")
    op.drop_column("app_users", "role")
