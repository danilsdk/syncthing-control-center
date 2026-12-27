"""Bind two consenting installer profiles to A19 storage and A24 metadata only."""

from uuid import UUID

from sqlalchemy import select

from app.agents import direct_files, file_checks, local_inventory
from app.agents import files_protocol as files
from app.agents import inventory_protocol as inventory
from app.agents import protocol as wire
from app.models import DeliveryVersion, DeviceAgent, Folder, ManagedNode


def enrolled(agent):
    # Only register_lan_observer creates an already confirmed, zero-lifetime invitation.
    return (
        agent is not None
        and agent.revoked_at is None
        and agent.confirmed_at is not None
        and agent.created_at == agent.confirmed_at == agent.expires_at
    )


def permission(agent, folder_id, enabled):
    policies = {p["folder_id"]: p for p in agent.folders}
    if not enabled and folder_id not in policies:
        return
    policies[folder_id] = dict(
        policies.get(folder_id, wire.AgentFolderPolicy(folder_id=folder_id).model_dump()),
        allow_files=enabled,
    )
    agent.folders = wire.AgentPolicy(folders=list(policies.values())).model_dump(mode="json")[
        "folders"
    ]
    if not enabled and agent.observation:
        agent.observation = dict(
            agent.observation,
            folders=[
                dict(item, can_verify_files=False, can_transfer_files=False)
                if item["folder_id"] == folder_id
                else item
                for item in agent.observation["folders"]
            ],
        )


def resolve(db, local_id, binding, *, lock=False):
    """The UUID of the center copy is authoritative, even after a restart."""
    local = db.get(DeviceAgent, local_id, with_for_update=lock)
    other = db.get(DeviceAgent, UUID(binding["agent"]), with_for_update=lock)
    if not enrolled(local) or not enrolled(other):
        return None
    for registration, key in ((local, "source"), (other, "target")):
        node = db.get(ManagedNode, UUID(binding[key]["node_id"]))
        if (
            not node
            or not node.enabled
            or node.id != registration.node_id
            or node.syncthing_device_id != registration.device_id
            or registration.device_id != binding[key]["device_id"]
            or (node.connection_ref is None) != (key == "target")
        ):
            return None
    folder = db.scalar(
        select(Folder).filter_by(
            node_id=local.node_id, syncthing_folder_id=binding["folder"], present=True
        )
    )
    if not folder or binding.get("copy") not in (None, str(folder.id)):
        return None
    return local, other, folder


def activate(service, settings, local_id, binding):
    resolved = resolve(service.db, local_id, binding, lock=True)
    if not resolved:
        return None
    local, other, folder = resolved
    view = direct_files.storage(service.db, folder.id, settings)
    members = tuple(files.DirectMember(agent_id=a.id) for a in (local, other))
    if view.server_copy_configured or (
        view.revision and (view.members != members or view.source_agent_id != local.id)
    ):
        # Never replace an existing storage group or its browser permissions.
        return None
    for agent in (local, other):
        permission(agent, binding["folder"], True)
    service.db.flush()
    direct_files.change_storage(
        service.db,
        settings,
        folder.id,
        files.StorageChange(
            mode="device_only",
            source_agent_id=local.id,
            members=members,
            confirm=True,
            expected_revision=view.revision,
        ),
        service.clock.now_utc(),
    )
    return str(folder.id)


def current(db, settings, local_id, binding):
    if not binding.get("copy") or not (resolved := resolve(db, local_id, binding)):
        return False
    local, other, folder = resolved
    view = direct_files.storage(db, folder.id, settings)
    return (
        view.mode == "device_only"
        and view.source_agent_id == local.id
        and view.members == tuple(files.DirectMember(agent_id=a.id) for a in (local, other))
        and all(
            any(p["folder_id"] == binding["folder"] and p.get("allow_files") for p in agent.folders)
            for agent in (local, other)
        )
    )


def metadata(service, settings, credential, kind, payload, copies):
    """Only issue/read proofs for the locally enabled folder UUIDs. No transfer endpoint."""
    if kind == "inventory":
        request = inventory.InventoryRequest.model_validate(payload)
        if not set(request.folders) <= copies.keys():
            raise ValueError
        plans = local_inventory.offer(service, credential, request)
        return [
            plan.model_dump(mode="json")
            for plan in plans
            if str(plan.folder_uuid) == copies.get(plan.folder_id)
        ]
    if kind == "inventory_report":
        report = inventory.InventoryReport.model_validate(payload)
        if str(report.folder_uuid) not in copies.values():
            raise ValueError
        local_inventory.report(service, credential, report)
    elif kind == "verify":
        plans = file_checks.offer(service, credential, settings)
        return [
            plan.model_dump(mode="json")
            for plan in plans
            if str(service.db.get(DeliveryVersion, plan.version_id).folder_id)
            == copies.get(plan.folder_id)
        ]
    elif kind == "verification":
        receipt = files.VerificationReceipt.model_validate(payload)
        version = service.db.get(DeliveryVersion, receipt.version_id)
        if not version or str(version.folder_id) not in copies.values():
            raise ValueError
        file_checks.receipt(service, credential, settings, receipt)
    else:
        raise ValueError
