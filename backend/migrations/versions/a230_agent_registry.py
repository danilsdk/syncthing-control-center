"""Link confirmed device agents to the registry without inventing a REST connection."""

import sqlalchemy as sa
from alembic import op

revision = "a230_agent_registry"
down_revision = "a190_direct_files"
branch_labels = None
depends_on = None


def upgrade():
    op.alter_column("managed_nodes", "connection_ref", nullable=True)
    op.add_column(
        "device_agents",
        sa.Column("node_id", sa.Uuid(), sa.ForeignKey("managed_nodes.id", ondelete="RESTRICT")),
    )
    op.create_index("ix_device_agents_node_id", "device_agents", ["node_id"])
    # Do not import an old sample as fresh data. The next valid heartbeat fills
    # the folder cache. A pre-existing direct connection always keeps its cache.
    op.execute("""
        INSERT INTO managed_nodes (id, display_name, syncthing_device_id)
        SELECT gen_random_uuid(), a.display_name, a.device_id
        FROM device_agents a
        WHERE a.confirmed_at IS NOT NULL AND a.revoked_at IS NULL
          AND NOT EXISTS (
              SELECT 1 FROM managed_nodes n WHERE n.syncthing_device_id = a.device_id
          )
    """)
    op.execute("""
        UPDATE device_agents a SET node_id = n.id
        FROM managed_nodes n
        WHERE a.confirmed_at IS NOT NULL AND a.revoked_at IS NULL
          AND a.device_id = n.syncthing_device_id
          AND NOT EXISTS (
              SELECT 1 FROM managed_nodes m
              WHERE m.syncthing_device_id = a.device_id AND m.id <> n.id
          )
    """)


def downgrade():
    # Keep folder UUIDs and dependent history. Older versions require an alias,
    # so leave the preserved rows disabled and never attach a live endpoint.
    op.execute("""
        UPDATE managed_nodes SET enabled = false, api_status = 'unknown',
               connection_ref = 'archived-' || id::text
        WHERE connection_ref IS NULL
    """)
    op.alter_column("managed_nodes", "connection_ref", nullable=False)
    op.drop_index("ix_device_agents_node_id", table_name="device_agents")
    op.drop_column("device_agents", "node_id")
