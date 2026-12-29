"""Preserve version-specific assignments without inventing their pre-upgrade history."""

import sqlalchemy as sa
from alembic import op

revision = "a340_delivery_revisions"
down_revision = "a250_delivery_goals"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "delivery_goal_revisions",
        sa.Column(
            "version_id",
            sa.Uuid(),
            sa.ForeignKey("delivery_versions.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("revision", sa.Integer(), primary_key=True),
        sa.Column("origin", sa.Text(), nullable=False),
        sa.Column("author_id", sa.Uuid()),
        sa.Column("recorded_at", sa.DateTime(timezone=True)),
        sa.Column("rule_revision", sa.Integer()),
        sa.Column("required_device_ids", sa.ARRAY(sa.String(63)), nullable=False),
        sa.Column("required_evidence", sa.Text(), nullable=False),
        sa.Column("deadline_at", sa.DateTime(timezone=True)),
        sa.Column("original", sa.Boolean(), nullable=False),
        sa.CheckConstraint("revision > 0", name="revision"),
        sa.CheckConstraint("required_evidence IN ('syncthing', 'device_bytes')", name="evidence"),
        sa.CheckConstraint(
            "(origin = 'legacy' AND revision = 1 AND author_id IS NULL AND recorded_at IS NULL)"
            " OR (origin IN ('manual', 'rule') AND author_id IS NOT NULL"
            " AND recorded_at IS NOT NULL)",
            name="origin",
        ),
        sa.CheckConstraint("(origin = 'rule') = (rule_revision IS NOT NULL)", name="rule_link"),
        sa.CheckConstraint(
            "NOT original OR (deadline_at IS NOT NULL AND cardinality(required_device_ids) > 0)",
            name="timed_assignment",
        ),
    )
    op.execute("""
        INSERT INTO delivery_goal_revisions
            (version_id, revision, origin, required_device_ids, required_evidence,
             deadline_at, original)
        SELECT v.id, 1, 'legacy',
               coalesce(array_agg(r.device_id ORDER BY r.device_id)
                        FILTER (WHERE r.required), ARRAY[]::varchar(63)[]),
               v.required_evidence, v.deadline_at,
               v.deadline_at IS NOT NULL AND count(*) FILTER (WHERE r.required) > 0
        FROM delivery_versions v
        LEFT JOIN delivery_recipients r ON r.version_id = v.id
        GROUP BY v.id
    """)
    op.create_index(
        "uq_delivery_goal_original",
        "delivery_goal_revisions",
        ["version_id"],
        unique=True,
        postgresql_where=sa.text("original"),
    )


def downgrade():
    # The live policy is still held by delivery_versions and delivery_recipients.
    op.drop_table("delivery_goal_revisions")
