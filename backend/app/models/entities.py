"""A0 data model. Cross-row scheduling and state transitions belong to services."""

from datetime import datetime, time
from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy import (
    ARRAY,
    CHAR,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    SmallInteger,
    String,
    Text,
    Time,
    UniqueConstraint,
    func,
    select,
    text,
    update,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, IdentityMixin, TimestampsMixin

if TYPE_CHECKING:
    from app.contracts.dto import DisableRuleAndPause, ManualPauseRequest, TemporaryPause


class ProvisioningAttempt(IdentityMixin, Base):
    """Committed before a remote write. Immutable target and preview, separate result."""

    __tablename__ = "provisioning_attempts"
    __table_args__ = (
        UniqueConstraint("operation_id", "sequence"),
        CheckConstraint("sequence > 0 AND position BETWEEN 0 AND 3", name="step_range"),
        CheckConstraint("action IN ('add_device', 'create_folder', 'add_member')", name="action"),
        CheckConstraint(
            "status IN ('started', 'verified', 'unknown', 'rejected', 'changed')", name="status"
        ),
        CheckConstraint("(status = 'verified') = (verified_digest IS NOT NULL)", name="evidence"),
        CheckConstraint("(status = 'started') = (checked_at IS NULL)", name="checked"),
    )

    operation_id: Mapped[UUID] = mapped_column()
    sequence: Mapped[int] = mapped_column()
    owner_id: Mapped[UUID] = mapped_column()
    node_id: Mapped[UUID] = mapped_column()
    folder_id: Mapped[str] = mapped_column(String(255))
    position: Mapped[int] = mapped_column()
    action: Mapped[str] = mapped_column(String(16))
    plan_digest: Mapped[str] = mapped_column(CHAR(64))
    before_json: Mapped[str] = mapped_column(Text())
    status: Mapped[str] = mapped_column(String(12))
    verified_digest: Mapped[str | None] = mapped_column(CHAR(64))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class FileUpload(Base):
    __tablename__ = "file_uploads"
    __table_args__ = (
        CheckConstraint("id ~ '^[0-9a-f]{16}$'", name="id_format"),
        CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="digest_format"),
        CheckConstraint("binding ~ '^[0-9a-f]{64}$'", name="binding_format"),
        CheckConstraint("size BETWEEN 1 AND 15728640", name="size_range"),
        CheckConstraint(
            "(published_at IS NULL AND octet_length(data) <= size) OR "
            "(published_at IS NOT NULL AND octet_length(data) = 0)",
            name="data_state",
        ),
    )

    folder_id: Mapped[UUID] = mapped_column(
        ForeignKey("folders.id", ondelete="CASCADE"), primary_key=True
    )
    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    owner_id: Mapped[UUID] = mapped_column(ForeignKey("app_users.id", ondelete="RESTRICT"))
    filename: Mapped[str] = mapped_column(String(100))
    temporary_name: Mapped[str] = mapped_column(String(64))
    size: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(CHAR(64))
    binding: Mapped[str] = mapped_column(CHAR(64))
    data: Mapped[bytes] = mapped_column(LargeBinary)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DeliveryVersion(IdentityMixin, Base):
    __tablename__ = "delivery_versions"
    __table_args__ = (
        UniqueConstraint("folder_id", "upload_id"),
        CheckConstraint("binding ~ '^[0-9a-f]{64}$'", name="binding_format"),
        CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="digest_format"),
        CheckConstraint("size BETWEEN 1 AND 15728640", name="size_range"),
        CheckConstraint("source IN ('web', 'local')", name="source_kind"),
        CheckConstraint("(source = 'web') = (upload_id IS NOT NULL)", name="web_receipt"),
        CheckConstraint("required_evidence IN ('syncthing', 'device_bytes')", name="evidence_kind"),
        CheckConstraint("ended_at >= discovered_at", name="end_time"),
        Index(
            "uq_delivery_versions_current_name",
            "folder_id",
            "binding",
            "filename",
            unique=True,
            postgresql_where=text("ended_at IS NULL"),
        ),
        Index("ix_delivery_versions_history", "folder_id", "discovered_at", "id"),
    )

    folder_id: Mapped[UUID] = mapped_column(ForeignKey("folders.id", ondelete="CASCADE"))
    binding: Mapped[str] = mapped_column(CHAR(64))
    previous_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("delivery_versions.id", ondelete="SET NULL")
    )
    filename: Mapped[str] = mapped_column(String(255))
    size: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(CHAR(64))
    source: Mapped[str] = mapped_column(Text)
    upload_id: Mapped[str | None] = mapped_column(String(16))
    discovered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deadline_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    goal_revision: Mapped[int | None] = mapped_column(Integer)
    required_evidence: Mapped[str] = mapped_column(Text, server_default=text("'syncthing'"))
    device_only: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))


class DeliveryGoalRevision(Base):
    """Append-only assignment for a specific file version, independent of the live policy."""

    __tablename__ = "delivery_goal_revisions"
    __table_args__ = (
        CheckConstraint("revision > 0", name="revision"),
        CheckConstraint("required_evidence IN ('syncthing', 'device_bytes')", name="evidence"),
        CheckConstraint(
            "(origin = 'legacy' AND revision = 1 AND author_id IS NULL AND recorded_at IS NULL)"
            " OR (origin IN ('manual', 'rule') AND author_id IS NOT NULL"
            " AND recorded_at IS NOT NULL)",
            name="origin",
        ),
        CheckConstraint("(origin = 'rule') = (rule_revision IS NOT NULL)", name="rule_link"),
        CheckConstraint(
            "NOT original OR (deadline_at IS NOT NULL AND cardinality(required_device_ids) > 0)",
            name="timed_assignment",
        ),
        Index(
            "uq_delivery_goal_original",
            "version_id",
            unique=True,
            postgresql_where=text("original"),
        ),
    )
    version_id: Mapped[UUID] = mapped_column(
        ForeignKey("delivery_versions.id", ondelete="CASCADE"), primary_key=True
    )
    revision: Mapped[int] = mapped_column(Integer, primary_key=True)
    origin: Mapped[str] = mapped_column(Text)
    author_id: Mapped[UUID | None]
    recorded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    rule_revision: Mapped[int | None] = mapped_column(Integer)
    required_device_ids: Mapped[list[str]] = mapped_column(ARRAY(String(63)))
    required_evidence: Mapped[str] = mapped_column(Text)
    deadline_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    original: Mapped[bool] = mapped_column(Boolean)


class DeliveryRecipient(Base):
    __tablename__ = "delivery_recipients"
    __table_args__ = (
        CheckConstraint(
            "state IN ('waiting','available','paused','offline','stale')", name="status"
        ),
        CheckConstraint("confirmed_at <= observed_at", name="observation_time"),
        CheckConstraint("state <> 'available' OR confirmed_at IS NOT NULL", name="confirmation"),
    )

    version_id: Mapped[UUID] = mapped_column(
        ForeignKey("delivery_versions.id", ondelete="CASCADE"), primary_key=True
    )
    device_id: Mapped[str] = mapped_column(String(63), primary_key=True)
    state: Mapped[str] = mapped_column(Text)
    required: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    bytes_agent_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("device_agents.id", ondelete="RESTRICT")
    )
    bytes_check_id: Mapped[UUID | None]
    bytes_lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    bytes_result: Mapped[str | None] = mapped_column(Text)
    bytes_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    bytes_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    bytes_first_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DirectFolder(Base):
    __tablename__ = "direct_folders"
    __table_args__ = (
        CheckConstraint("revision > 0", name="positive_revision"),
        CheckConstraint("device_only = (source_agent_id IS NOT NULL)", name="mode_source"),
    )

    folder_id: Mapped[UUID] = mapped_column(
        ForeignKey("folders.id", ondelete="CASCADE"), primary_key=True
    )
    revision: Mapped[int] = mapped_column(Integer)
    device_only: Mapped[bool] = mapped_column(Boolean)
    source_agent_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("device_agents.id", ondelete="RESTRICT")
    )
    members: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)


class DirectGoalRule(Base):
    """Immutable defaults for future versions of a specific direct storage group."""

    __tablename__ = "direct_goal_rules"
    __table_args__ = (
        CheckConstraint("revision > 0 AND storage_revision > 0", name="revisions"),
        CheckConstraint("minutes BETWEEN 1 AND 43200", name="minutes"),
    )
    folder_id: Mapped[UUID] = mapped_column(
        ForeignKey("direct_folders.folder_id", ondelete="CASCADE"), primary_key=True
    )
    revision: Mapped[int] = mapped_column(Integer, primary_key=True)
    storage_revision: Mapped[int] = mapped_column(Integer)
    required_device_ids: Mapped[list[str]] = mapped_column(ARRAY(String(63)))
    minutes: Mapped[int | None] = mapped_column(Integer)
    author_id: Mapped[UUID]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class DeviceInventory(Base):
    """Last bounded directory report and outstanding grant for one registration."""

    __tablename__ = "device_inventories"

    folder_id: Mapped[UUID] = mapped_column(
        ForeignKey("direct_folders.folder_id", ondelete="CASCADE"), primary_key=True
    )
    agent_id: Mapped[UUID] = mapped_column(
        ForeignKey("device_agents.id", ondelete="CASCADE"), primary_key=True
    )
    revision: Mapped[int] = mapped_column(Integer)
    request_id: Mapped[UUID | None]
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    observed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(16))
    files: Mapped[dict[str, Any]] = mapped_column(JSONB)


class DirectTransfer(Base):
    __tablename__ = "direct_transfers"
    __table_args__ = (
        CheckConstraint("method IN ('GET', 'PUT')", name="method"),
        Index("ix_direct_transfers_expiry", "expires_at"),
    )

    token_digest: Mapped[str] = mapped_column(CHAR(64), primary_key=True)
    folder_id: Mapped[UUID] = mapped_column(ForeignKey("folders.id", ondelete="CASCADE"))
    agent_id: Mapped[UUID] = mapped_column(ForeignKey("device_agents.id", ondelete="CASCADE"))
    user_id: Mapped[UUID] = mapped_column(ForeignKey("app_users.id", ondelete="CASCADE"))
    version_id: Mapped[UUID]
    revision: Mapped[int] = mapped_column(Integer)
    origin: Mapped[str] = mapped_column(String(255))
    method: Mapped[str] = mapped_column(String(3))
    filename: Mapped[str] = mapped_column(String(255))
    size: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(CHAR(64))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AppUser(IdentityMixin, TimestampsMixin, Base):
    __tablename__ = "app_users"
    __table_args__ = (
        UniqueConstraint("login"),
        CheckConstraint("login ~ '^[a-z0-9_.-]{1,64}$'", name="normalized_login"),
        CheckConstraint("btrim(password_hash) <> ''", name="password_hash_nonempty"),
        CheckConstraint("role IN ('administrator','operator')", name="role"),
        Index(
            "uq_app_users_single_administrator",
            "role",
            unique=True,
            postgresql_where=text("role = 'administrator'"),
        ),
    )

    login: Mapped[str] = mapped_column(String(64))
    password_hash: Mapped[str] = mapped_column(Text)
    role: Mapped[str] = mapped_column(String(16), server_default=text("'operator'"))
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ManagedNode(IdentityMixin, TimestampsMixin, Base):
    __tablename__ = "managed_nodes"
    __table_args__ = (
        UniqueConstraint("connection_ref"),
        CheckConstraint("btrim(display_name) <> ''", name="display_name_nonempty"),
        CheckConstraint("connection_ref ~ '^[a-z][a-z0-9_-]{0,63}$'", name="connection_alias"),
        CheckConstraint(
            "api_status IN ('unknown','ok','unreachable','auth_error',"
            "'invalid_response','identity_mismatch')",
            name="api_status",
        ),
        CheckConstraint("last_event_id >= 0", name="cursor_nonnegative"),
        CheckConstraint(
            "(source_start_time_raw IS NULL AND source_session_id IS NULL AND last_event_id = 0) "
            "OR (source_start_time_raw IS NOT NULL AND btrim(source_start_time_raw) <> '' "
            "AND source_session_id IS NOT NULL)",
            name="source_session_pair",
        ),
        CheckConstraint("source_session_id ~ '^[0-9a-f]{64}$'", name="source_session_hash"),
        CheckConstraint(
            "source_stream_anchor IS NULL OR (source_session_id IS NOT NULL AND "
            "jsonb_typeof(source_stream_anchor) = 'object' AND "
            "source_stream_anchor ?& ARRAY['id','time_raw','fingerprint'] AND "
            "source_stream_anchor - ARRAY['id','time_raw','fingerprint'] = '{}'::jsonb AND "
            "jsonb_typeof(source_stream_anchor->'id') = 'number' AND "
            "CASE WHEN source_stream_anchor->>'id' ~ '^[1-9][0-9]{0,18}$' "
            "THEN (source_stream_anchor->>'id')::numeric <= 9223372036854775807 "
            "ELSE false END AND "
            "jsonb_typeof(source_stream_anchor->'time_raw') = 'string' AND "
            "source_stream_anchor->>'time_raw' ~ "
            "'^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
            "([.][0-9]+)?(Z|[+-][0-9]{2}:[0-9]{2})$' AND "
            "jsonb_typeof(source_stream_anchor->'fingerprint') = 'string' AND "
            "source_stream_anchor->>'fingerprint' ~ '^[0-9a-f]{64}$')",
            name="stream_anchor",
        ),
        CheckConstraint("last_seen_at <= last_checked_at", name="seen_before_check"),
    )

    display_name: Mapped[str] = mapped_column(String(80))
    connection_ref: Mapped[str | None] = mapped_column(String(64))
    enabled: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    syncthing_device_id: Mapped[str | None] = mapped_column(Text)
    api_status: Mapped[str] = mapped_column(Text, server_default=text("'unknown'"))
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    source_start_time_raw: Mapped[str | None] = mapped_column(Text)
    source_session_id: Mapped[str | None] = mapped_column(CHAR(64))
    source_stream_anchor: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    last_event_id: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))


class DeviceAgent(IdentityMixin, Base):
    __tablename__ = "device_agents"
    __table_args__ = (
        Index(
            "uq_device_agents_live_device",
            "device_id",
            unique=True,
            postgresql_where=text("revoked_at IS NULL"),
        ),
        CheckConstraint(
            "confirmed_at IS NULL OR credential_digest IS NOT NULL", name="confirmed_claim"
        ),
    )

    node_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("managed_nodes.id", ondelete="RESTRICT"), index=True
    )
    device_id: Mapped[str] = mapped_column(String(63))
    display_name: Mapped[str] = mapped_column(String(80))
    folders: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    invitation_digest: Mapped[str] = mapped_column(CHAR(64))
    credential_digest: Mapped[str | None] = mapped_column(CHAR(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_contact_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_observed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    observation: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    error: Mapped[str | None] = mapped_column(Text)
    version: Mapped[str | None] = mapped_column(String(14))


class DeviceAgentCommand(Base):
    __tablename__ = "device_agent_commands"
    __table_args__ = (
        Index(
            "uq_device_agent_commands_active",
            "agent_id",
            unique=True,
            postgresql_where=text("status IN ('pending', 'started')"),
        ),
        CheckConstraint(
            "status IN ('pending', 'started', 'applied', 'unchanged', 'rejected', "
            "'unknown', 'expired', 'revoked')",
            name="valid_status",
        ),
        CheckConstraint(
            "(status IN ('applied', 'unchanged')) = (observed_paused IS NOT NULL) "
            "AND (observed_paused IS NULL OR observed_paused = paused)",
            name="verified_result",
        ),
    )

    agent_id: Mapped[UUID] = mapped_column(
        ForeignKey("device_agents.id", ondelete="RESTRICT"), primary_key=True
    )
    command_id: Mapped[UUID] = mapped_column(primary_key=True)
    folder_id: Mapped[str] = mapped_column(String(255))
    paused: Mapped[bool] = mapped_column(Boolean)
    status: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    observed_paused: Mapped[bool | None] = mapped_column(Boolean)


class Folder(IdentityMixin, TimestampsMixin, Base):
    __tablename__ = "folders"
    __table_args__ = (
        UniqueConstraint("node_id", "syncthing_folder_id", name="uq_folders_node_external_id"),
        UniqueConstraint("id", "node_id", name="uq_folders_id_node_id"),
        CheckConstraint("btrim(syncthing_folder_id) <> ''", name="external_id_nonempty"),
        CheckConstraint("btrim(label) <> ''", name="label_nonempty"),
        CheckConstraint(
            "(actual_paused IS NULL) = (config_observed_at IS NULL)", name="config_pair"
        ),
        CheckConstraint(
            "(runtime_state IS NULL) = (runtime_observed_at IS NULL)", name="runtime_pair"
        ),
        CheckConstraint("need_bytes >= 0 AND pull_errors >= 0", name="counters_nonnegative"),
        CheckConstraint(
            "topology_mode IN ('sendreceive','sendonly','receiveonly','receiveencrypted')",
            name="topology_mode",
        ),
        CheckConstraint(
            "topology_observed_at IS NOT NULL OR "
            "(topology_mode IS NULL AND topology_device_ids IS NULL)",
            name="topology_observation",
        ),
        CheckConstraint(
            "(runtime_error_code IS NULL) = (runtime_error_at IS NULL)",
            name="runtime_error_pair",
        ),
    )

    node_id: Mapped[UUID] = mapped_column(ForeignKey("managed_nodes.id", ondelete="RESTRICT"))
    syncthing_folder_id: Mapped[str] = mapped_column(String(255))
    label: Mapped[str] = mapped_column(String(80))
    present: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    actual_paused: Mapped[bool | None] = mapped_column(Boolean)
    config_observed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    runtime_state: Mapped[str | None] = mapped_column(Text)
    runtime_observed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    need_bytes: Mapped[int | None] = mapped_column(BigInteger)
    pull_errors: Mapped[int | None] = mapped_column(BigInteger)
    topology_mode: Mapped[str | None] = mapped_column(Text)
    topology_device_ids: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    topology_observed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    runtime_error_code: Mapped[str | None] = mapped_column(Text)
    runtime_error_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class FolderGrant(Base):
    __tablename__ = "folder_grants"

    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("app_users.id", ondelete="CASCADE"), primary_key=True
    )
    folder_id: Mapped[UUID] = mapped_column(
        ForeignKey("folders.id", ondelete="CASCADE"), primary_key=True
    )
    view_status: Mapped[bool] = mapped_column(Boolean)
    read_files: Mapped[bool] = mapped_column(Boolean)
    upload_files: Mapped[bool] = mapped_column(Boolean)
    manage_folder: Mapped[bool] = mapped_column(Boolean)


class AccessAudit(IdentityMixin, Base):
    __tablename__ = "access_audit"
    __table_args__ = (
        CheckConstraint("result IN ('succeeded','denied','failed')", name="result"),
        Index("ix_access_audit_time", "occurred_at", "id"),
    )

    actor_id: Mapped[UUID] = mapped_column()
    action: Mapped[str] = mapped_column(String(32))
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    object_id: Mapped[UUID] = mapped_column()
    subject_id: Mapped[UUID | None] = mapped_column()
    result: Mapped[str] = mapped_column(String(12))


class NotificationPreference(Base):
    __tablename__ = "notification_preferences"
    __table_args__ = (CheckConstraint("delay_seconds BETWEEN 60 AND 86400", name="delay_range"),)

    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("app_users.id", ondelete="CASCADE"), primary_key=True
    )
    folder_id: Mapped[UUID] = mapped_column(
        ForeignKey("folders.id", ondelete="CASCADE"), primary_key=True
    )
    enabled: Mapped[bool] = mapped_column(Boolean)
    delay_seconds: Mapped[int] = mapped_column(Integer)


class NotificationDelivery(IdentityMixin, Base):
    __tablename__ = "notification_deliveries"
    __table_args__ = (
        UniqueConstraint("user_id", "folder_id", "kind", "event_id"),
        CheckConstraint("kind IN ('test','delivery_delayed','delivery_recovered')", name="kind"),
        CheckConstraint("state IN ('pending','sent','cancelled','failed')", name="state"),
        CheckConstraint("attempts >= 0", name="attempts_nonnegative"),
        Index(
            "ix_notification_deliveries_due",
            "next_attempt_at",
            "id",
            postgresql_where=text("state = 'pending'"),
        ),
    )

    user_id: Mapped[UUID] = mapped_column(ForeignKey("app_users.id", ondelete="CASCADE"))
    folder_id: Mapped[UUID] = mapped_column(ForeignKey("folders.id", ondelete="CASCADE"))
    event_id: Mapped[UUID] = mapped_column()
    kind: Mapped[str] = mapped_column(String(24))
    state: Mapped[str] = mapped_column(String(12))
    attempts: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SyncRule(IdentityMixin, TimestampsMixin, Base):
    __tablename__ = "sync_rules"
    __table_args__ = (
        CheckConstraint("days_mask BETWEEN 1 AND 127", name="days_mask"),
        CheckConstraint("version >= 1", name="version_positive"),
        CheckConstraint("btrim(timezone) <> ''", name="timezone_nonempty"),
        CheckConstraint("start_time <> end_time", name="window_nonempty"),
        CheckConstraint(
            "EXTRACT(SECOND FROM start_time) = 0 AND EXTRACT(SECOND FROM end_time) = 0 "
            "AND start_time < TIME '24:00' AND end_time < TIME '24:00'",
            name="minute_precision",
        ),
        Index(
            "uq_sync_rules_active_folder",
            "folder_id",
            unique=True,
            postgresql_where=text("enabled IS TRUE"),
        ),
    )

    folder_id: Mapped[UUID] = mapped_column(ForeignKey("folders.id", ondelete="RESTRICT"))
    timezone: Mapped[str] = mapped_column(String(64), server_default=text("'Europe/Moscow'"))
    days_mask: Mapped[int] = mapped_column(SmallInteger)
    start_time: Mapped[time] = mapped_column(Time(timezone=False))
    end_time: Mapped[time] = mapped_column(Time(timezone=False))
    enabled: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    version: Mapped[int] = mapped_column(Integer, server_default=text("1"))

    @classmethod
    def advance_for_manual(cls, request: "DisableRuleAndPause | TemporaryPause"):
        """An update to execute with the new intent under the same folder lock and transaction."""
        return (
            update(cls)
            .where(
                cls.id == request.rule_id,
                cls.folder_id == request.folder_id,
                cls.enabled.is_(True),
                cls.version == request.expected_version,
            )
            .values(enabled=request.mode == "override", version=cls.version + 1)
            .returning(cls.version)
        )


class CommandExecution(IdentityMixin, Base):
    __tablename__ = "command_executions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["folder_id", "node_id"], ["folders.id", "folders.node_id"], ondelete="RESTRICT"
        ),
        CheckConstraint("source IN ('rule','manual')", name="source"),
        CheckConstraint("rule_version >= 1", name="rule_version_positive"),
        CheckConstraint(
            "(source = 'rule' AND rule_version IS NOT NULL AND rule_snapshot IS NOT NULL "
            "AND jsonb_typeof(rule_snapshot) = 'object' "
            "AND requested_by IS NULL AND idempotency_key IS NULL) OR "
            "(source = 'manual' AND rule_id IS NULL AND rule_version IS NULL "
            "AND rule_snapshot IS NULL AND requested_by IS NOT NULL "
            "AND idempotency_key IS NOT NULL)",
            name="source_fields",
        ),
        CheckConstraint(
            "(manual_mode IS NULL AND manual_rule_id IS NULL AND manual_rule_version IS NULL "
            "AND override_expires_at IS NULL AND (source <> 'manual' OR desired_paused IS FALSE)) "
            "OR (source = 'manual' AND manual_mode IS NOT NULL AND ("
            "(manual_mode = 'set' AND manual_rule_id IS NULL AND manual_rule_version IS NULL "
            "AND override_expires_at IS NULL) OR "
            "(manual_rule_id IS NOT NULL AND manual_rule_version IS NOT NULL "
            "AND manual_rule_version BETWEEN 1 AND 2147483646 AND ("
            "(manual_mode = 'disable_rule' AND override_expires_at IS NULL) OR "
            "(manual_mode = 'override' AND override_expires_at IS NOT NULL "
            "AND override_expires_at > created_at "
            "AND (status <> 'applied' OR (verified_at IS NOT NULL "
            "AND verified_at < override_expires_at)))))))",
            name="manual_details",
        ),
        CheckConstraint(
            "status IN ('pending','applied','failed','unknown','cancelled')", name="status"
        ),
        CheckConstraint("source_session_id ~ '^[0-9a-f]{64}$'", name="source_session_hash"),
        CheckConstraint(
            "(status = 'pending' AND completed_at IS NULL AND verified_at IS NULL "
            "AND error_code IS NULL) OR (status <> 'pending' AND completed_at IS NOT NULL)",
            name="completion",
        ),
        CheckConstraint(
            "status <> 'applied' OR (sent_at IS NOT NULL AND verified_at IS NOT NULL "
            "AND observed_paused IS NOT NULL AND observed_paused = desired_paused "
            "AND restart_required IS FALSE AND source_session_id IS NOT NULL "
            "AND error_code IS NULL)",
            name="applied_evidence",
        ),
        CheckConstraint(
            "status NOT IN ('failed','unknown','cancelled') OR "
            "(error_code IS NOT NULL AND btrim(error_code) <> '')",
            name="failure_reason",
        ),
        CheckConstraint("status <> 'cancelled' OR sent_at IS NULL", name="cancelled_unsent"),
        CheckConstraint(
            "(sent_at IS NULL OR sent_at >= created_at) AND "
            "(completed_at IS NULL OR completed_at >= created_at) AND "
            "(sent_at IS NULL OR completed_at IS NULL OR sent_at <= completed_at) AND "
            "(verified_at IS NULL OR (sent_at IS NOT NULL AND completed_at IS NOT NULL "
            "AND verified_at >= sent_at AND verified_at <= completed_at))",
            name="time_order",
        ),
        Index(
            "uq_command_executions_pending_folder",
            "folder_id",
            unique=True,
            postgresql_where=text("status = 'pending'"),
        ),
        Index(
            "uq_command_executions_manual_key",
            "requested_by",
            "idempotency_key",
            unique=True,
            postgresql_where=text("source = 'manual'"),
        ),
        Index(
            "uq_command_executions_override_version",
            "manual_rule_id",
            "manual_rule_version",
            unique=True,
            postgresql_where=text("manual_mode = 'override'"),
        ),
        Index("ix_command_executions_node_completed", "node_id", "completed_at"),
        Index("ix_command_executions_folder_created", "folder_id", "created_at"),
        Index("ix_command_executions_rule_created", "rule_id", "created_at"),
    )

    node_id: Mapped[UUID] = mapped_column()
    folder_id: Mapped[UUID] = mapped_column()
    source: Mapped[str] = mapped_column(Text)
    rule_id: Mapped[UUID | None] = mapped_column(ForeignKey("sync_rules.id", ondelete="SET NULL"))
    rule_version: Mapped[int | None] = mapped_column(Integer)
    rule_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    requested_by: Mapped[UUID | None] = mapped_column(
        ForeignKey("app_users.id", ondelete="RESTRICT")
    )
    idempotency_key: Mapped[UUID | None] = mapped_column()
    manual_mode: Mapped[str | None] = mapped_column(Text)
    manual_rule_id: Mapped[UUID | None] = mapped_column()
    manual_rule_version: Mapped[int | None] = mapped_column(Integer)
    override_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    desired_paused: Mapped[bool] = mapped_column(Boolean)
    status: Mapped[str] = mapped_column(Text, server_default=text("'pending'"))
    observed_paused: Mapped[bool | None] = mapped_column(Boolean)
    restart_required: Mapped[bool | None] = mapped_column(Boolean)
    source_session_id: Mapped[str | None] = mapped_column(CHAR(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_code: Mapped[str | None] = mapped_column(String(80))

    @classmethod
    def pending_manual(
        cls, request: "ManualPauseRequest", *, node_id: UUID, user_id: UUID, now: datetime
    ) -> "CommandExecution":
        fields = request.model_dump()
        return cls(
            node_id=node_id,
            folder_id=request.folder_id,
            source="manual",
            requested_by=user_id,
            idempotency_key=request.idempotency_key,
            manual_mode=request.mode,
            manual_rule_id=fields.get("rule_id"),
            manual_rule_version=fields.get("expected_version"),
            override_expires_at=fields.get("expires_at"),
            desired_paused=request.desired_paused,
            status="pending",
            created_at=now,
        )

    def matches_manual(self, request: "ManualPauseRequest") -> bool:
        # Legacy resume is the same intent as an explicit set with paused=false.
        return self.source == "manual" and request.model_dump(exclude_none=True) == {
            key: value
            for key, value in {
                "folder_id": self.folder_id,
                "idempotency_key": self.idempotency_key,
                "mode": self.manual_mode or "set",
                "desired_paused": self.desired_paused,
                "rule_id": self.manual_rule_id,
                "expected_version": self.manual_rule_version,
                "expires_at": self.override_expires_at,
            }.items()
            if value is not None
        }

    @classmethod
    def active_override(cls, folder_id: UUID, now: datetime):
        """Read the override valid for the active version in the same SQL snapshot."""
        return (
            select(cls)
            .join(SyncRule, SyncRule.id == cls.manual_rule_id)
            .where(
                cls.folder_id == folder_id,
                cls.manual_mode == "override",
                cls.created_at <= now,
                cls.override_expires_at > now,
                SyncRule.folder_id == folder_id,
                SyncRule.enabled.is_(True),
                cls.manual_rule_version == SyncRule.version - 1,
            )
        )


class SyncEvent(IdentityMixin, Base):
    __tablename__ = "sync_events"
    __table_args__ = (
        ForeignKeyConstraint(
            ["folder_id", "node_id"], ["folders.id", "folders.node_id"], ondelete="RESTRICT"
        ),
        CheckConstraint("kind IN ('source','gap','restart')", name="kind"),
        CheckConstraint("source_session_id ~ '^[0-9a-f]{64}$'", name="source_session_hash"),
        CheckConstraint(
            "(kind = 'source' AND source_event_id IS NOT NULL AND source_event_id >= 1 "
            "AND occurred_at IS NOT NULL) OR (kind <> 'source' AND source_event_id IS NULL)",
            name="source_fields",
        ),
        CheckConstraint("btrim(event_type) <> ''", name="event_type_nonempty"),
        CheckConstraint(
            "(kind <> 'gap' OR event_type = 'HistoryGap') AND "
            "(kind <> 'restart' OR event_type IN ('SourceRestarted','SourceContinuityLost'))",
            name="marker_type",
        ),
        CheckConstraint(
            "jsonb_typeof(payload_summary) = 'object' AND "
            "payload_summary - "
            "ARRAY['from_id','to_id','state','previous_session_id'] = '{}'::jsonb",
            name="payload_allowlist",
        ),
        Index(
            "uq_sync_events_source_position",
            "node_id",
            "source_session_id",
            "source_event_id",
            unique=True,
            postgresql_where=text("kind = 'source'"),
        ),
        Index("ix_sync_events_node_received", "node_id", "received_at"),
        Index("ix_sync_events_folder_received", "folder_id", "received_at"),
    )

    node_id: Mapped[UUID] = mapped_column(ForeignKey("managed_nodes.id", ondelete="RESTRICT"))
    folder_id: Mapped[UUID | None] = mapped_column()
    kind: Mapped[str] = mapped_column(Text)
    source_session_id: Mapped[str] = mapped_column(CHAR(64))
    source_event_id: Mapped[int | None] = mapped_column(BigInteger)
    event_type: Mapped[str] = mapped_column(String(80))
    occurred_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    payload_summary: Mapped[dict[str, Any]] = mapped_column(
        JSONB(none_as_null=True), server_default=text("'{}'::jsonb")
    )


class StatusSnapshot(IdentityMixin, Base):
    __tablename__ = "status_snapshots"
    __table_args__ = (
        ForeignKeyConstraint(
            ["folder_id", "node_id"], ["folders.id", "folders.node_id"], ondelete="RESTRICT"
        ),
        CheckConstraint("scope IN ('node','folder')", name="scope"),
        CheckConstraint(
            "(scope = 'node' AND folder_id IS NULL AND actual_paused IS NULL "
            "AND runtime_state IS NULL AND need_bytes IS NULL AND pull_errors IS NULL) OR "
            "(scope = 'folder' AND folder_id IS NOT NULL)",
            name="scope_fields",
        ),
        CheckConstraint(
            "(success IS TRUE AND error_code IS NULL) OR "
            "(success IS FALSE AND error_code IS NOT NULL AND btrim(error_code) <> '' "
            "AND actual_paused IS NULL AND runtime_state IS NULL "
            "AND need_bytes IS NULL AND pull_errors IS NULL)",
            name="result_fields",
        ),
        CheckConstraint("need_bytes >= 0 AND pull_errors >= 0", name="counters_nonnegative"),
        Index("ix_status_snapshots_node_scope_observed", "node_id", "scope", "observed_at"),
        Index("ix_status_snapshots_folder_observed", "folder_id", "observed_at"),
    )

    node_id: Mapped[UUID] = mapped_column(ForeignKey("managed_nodes.id", ondelete="RESTRICT"))
    folder_id: Mapped[UUID | None] = mapped_column()
    scope: Mapped[str] = mapped_column(Text)
    observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    success: Mapped[bool] = mapped_column(Boolean)
    error_code: Mapped[str | None] = mapped_column(String(80))
    actual_paused: Mapped[bool | None] = mapped_column(Boolean)
    runtime_state: Mapped[str | None] = mapped_column(Text)
    need_bytes: Mapped[int | None] = mapped_column(BigInteger)
    pull_errors: Mapped[int | None] = mapped_column(BigInteger)
