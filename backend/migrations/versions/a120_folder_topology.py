"""Keep the latest topology and runtime failure alongside an existing folder.

Revision ID: a120_folder_topology
Revises: a101_stream_anchor
"""

import sqlalchemy as sa
from alembic import op

revision = "a120_folder_topology"
down_revision = "a101_stream_anchor"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("folders", sa.Column("topology_mode", sa.Text()))
    op.add_column("folders", sa.Column("topology_device_ids", sa.ARRAY(sa.Text())))
    op.add_column("folders", sa.Column("topology_observed_at", sa.DateTime(timezone=True)))
    op.add_column("folders", sa.Column("runtime_error_code", sa.Text()))
    op.add_column("folders", sa.Column("runtime_error_at", sa.DateTime(timezone=True)))
    op.create_check_constraint(
        "topology_mode",
        "folders",
        "topology_mode IN ('sendreceive','sendonly','receiveonly','receiveencrypted')",
    )
    op.create_check_constraint(
        "topology_observation",
        "folders",
        "topology_observed_at IS NOT NULL OR "
        "(topology_mode IS NULL AND topology_device_ids IS NULL)",
    )
    op.create_check_constraint(
        "runtime_error_pair",
        "folders",
        "(runtime_error_code IS NULL) = (runtime_error_at IS NULL)",
    )


def downgrade():
    for name in ("runtime_error_pair", "topology_observation", "topology_mode"):
        op.drop_constraint(op.f("ck_folders_" + name), "folders", type_="check")
    for name in (
        "runtime_error_at",
        "runtime_error_code",
        "topology_observed_at",
        "topology_device_ids",
        "topology_mode",
    ):
        op.drop_column("folders", name)
