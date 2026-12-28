"""Evaluate device-only versions using the current registration, inventory and byte proof."""

from dataclasses import dataclass
from typing import Literal

from sqlalchemy import select

from app.agents import direct_files as direct
from app.agents.local_inventory import samples
from app.agents.service import AgentService
from app.models import DeliveryRecipient, DeliveryVersion, Folder

from .diagnosis import Reason

Detail = Literal["mismatch", "changing", "access", "scan", "source_stale"]


@dataclass(frozen=True)
class Evidence:
    reason: Reason | None
    detail: Detail | None = None


def _member(agent, folder, now, *, source):
    if (
        agent is None
        or agent.revoked_at is not None
        or not agent.confirmed_at
        or not folder.present
        or not any(
            row["folder_id"] == folder.syncthing_folder_id and row.get("allow_files")
            for row in agent.folders
        )
    ):
        return Evidence("evidence_unavailable", "access")
    if (
        agent.last_contact_at
        and agent.last_contact_at < now
        and not AgentService._recent(agent.last_contact_at, now)
    ):
        return Evidence("source_offline" if source else "offline")
    if (
        not AgentService._recent(agent.last_contact_at, now)
        or not agent.observation
        or not direct.file_agent(agent, folder.syncthing_folder_id, now)
    ):
        return Evidence("unknown", "source_stale" if source else None)
    return None


def _paused(agent, folder):
    return any(
        item["folder_id"] == folder.syncthing_folder_id and item["paused"]
        for item in agent.observation["folders"]
    )


def evaluate(version, recipient, folder, source, agent, scans, scheduled, now):
    """Only a live match on this registration can resolve a previous delay."""
    if version.required_evidence != "device_bytes":
        return Evidence("evidence_unavailable")
    target_issue = _member(agent, folder, now, source=agent is source)
    source_issue = _member(source, folder, now, source=True)
    if target_issue:
        return target_issue
    name = version.filename
    expected = [version.size, version.sha256]
    scan = scans.get(agent.id)
    fresh = AgentService._recent(recipient.bytes_checked_at, now)
    if fresh and recipient.bytes_result == "mismatch":
        return Evidence("waiting", "mismatch")
    for report in scans.values():
        if report.observed_at < version.discovered_at or name not in report.files:
            continue
        if report.files[name] is None:
            return Evidence("unknown", "changing")
        if report.files[name] != expected:
            return Evidence("waiting", "mismatch")
    if (
        direct.recent_match(recipient, agent, now)
        and AgentService._recent(recipient.bytes_verified_at, now)
        and recipient.bytes_verified_at >= version.discovered_at
        and scan
        and scan.observed_at >= version.discovered_at
        and scan.status in {"complete", "settling"}
        and scan.files.get(name) == expected
    ):
        return Evidence(None)
    if source_issue:
        return source_issue
    for member in (source, agent):
        if _paused(member, folder):
            return Evidence("scheduled_pause" if member.id in scheduled else "paused")
    if not scan or scan.status not in {"complete", "settling"}:
        return Evidence("unknown", "scan")
    return Evidence("waiting")


def observations(db, mode, now, planned_copies):
    folder = db.get(Folder, mode.folder_id)
    devices, scans = samples(db, mode, folder, now)
    by_device = {agent.device_id: agent for agent in devices}
    source = next((agent for agent in devices if agent.id == mode.source_agent_id), None)
    # Rules belong to a copy on an exact node. Never infer one from a label.
    copies = dict(
        db.execute(
            select(Folder.node_id, Folder.id).where(
                Folder.node_id.in_([agent.node_id for agent in devices]),
                Folder.syncthing_folder_id == folder.syncthing_folder_id,
                Folder.present,
            )
        ).all()
    )
    planned = planned_copies(db, set(copies.values()), now)
    scheduled = {agent.id for agent in devices if copies.get(agent.node_id) in planned}
    rows = db.execute(
        select(DeliveryVersion, DeliveryRecipient)
        .join(DeliveryRecipient, DeliveryRecipient.version_id == DeliveryVersion.id)
        .where(
            DeliveryVersion.folder_id == mode.folder_id,
            DeliveryVersion.device_only,
            DeliveryVersion.binding == direct.direct_binding(mode),
            DeliveryVersion.ended_at.is_(None),
            DeliveryRecipient.required,
        )
        .order_by(DeliveryVersion.discovered_at, DeliveryVersion.id, DeliveryRecipient.device_id)
    )
    for version, recipient in rows:
        agent = by_device.get(recipient.device_id)
        evidence = evaluate(version, recipient, folder, source, agent, scans, scheduled, now)
        yield version, recipient, agent, evidence
