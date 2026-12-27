"""Poll the center, collect local evidence and execute only a fresh reserved command."""

from collections.abc import Callable
from time import monotonic, time
from uuid import UUID

from app.agents import protocol as wire
from app.contracts.interfaces import AdapterError
from app.syncthing_adapter.client import HttpSyncthingAdapter
from pydantic import ValidationError

from agent.center import Center, CenterError
from agent.profile import Profile

VERSION = "1.1.0"


class Worker:
    def __init__(
        self,
        profile: Profile,
        center: Center,
        adapter: HttpSyncthingAdapter,
        *,
        files=None,
        pause_guard: Callable[[str, str | None], bool] | None = None,
        ticks: Callable[[], float] = monotonic,
        wall_time: Callable[[], float] = time,
    ):
        self.profile = profile
        self.center = center
        self.adapter = adapter
        self.files = files
        self.pause_guard = pause_guard
        self.ticks = ticks
        self.wall_time = wall_time
        self.pending_receipt: tuple[UUID, wire.AgentReceipt] | None = None

    def _observe(self, policy: dict[str, bool], file_permissions: set[str]) -> wire.AgentHeartbeat:
        def collect(folder):
            state = need_bytes = None
            if not folder.paused:
                try:
                    runtime = self.adapter.read_runtime(folder.syncthing_folder_id)
                    state, need_bytes = runtime.state, runtime.need_bytes
                except AdapterError as error:
                    if error.code in {"identity_mismatch", "session_changed"}:
                        raise
            folder_id = folder.syncthing_folder_id
            return wire.AgentFolderObservation(
                folder_id=folder_id,
                label=folder.label,
                mode=folder.mode,
                device_ids=folder.device_ids,
                paused=folder.paused,
                can_pause=policy[folder_id],
                can_verify_files=folder_id in file_permissions and not folder.paused,
                can_transfer_files=folder_id in file_permissions
                and not folder.paused
                and self.files.listening,
                runtime_state=state,
                need_bytes=need_bytes,
            )

        failure = None
        observation = None
        try:
            before = self.adapter.read_system()
            folders = tuple(
                collect(folder)
                for folder in self.adapter.list_folders()
                if folder.syncthing_folder_id in policy
            )
            after = self.adapter.read_system()
            if before.device_id != self.profile.device_id or after.device_id != before.device_id:
                raise AdapterError("identity_mismatch")
            if before.source_session_id != after.source_session_id:
                raise AdapterError("session_changed")
            observation = wire.AgentObservation(
                folders=folders, source_session_id=after.source_session_id
            )
        except AdapterError as error:
            failure = error.code.value
        except ValidationError:
            failure = "invalid_response"
        return wire.AgentHeartbeat(
            device_id=self.profile.device_id,
            version=VERSION,
            observation=observation,
            error=failure,
        )

    def _perform(
        self, command: wire.AgentCommand, expected_session: str | None = None
    ) -> wire.AgentReceipt:
        identity = wire.AgentIdentity(device_id=self.profile.device_id)
        monotonic_start, wall_start = self.ticks(), self.wall_time()
        lease = self.center.start(command.command_id, identity)

        def can_write() -> bool:
            # Some monotonic clocks stop while the device is asleep. Check elapsed wall
            # time as well, without depending on the device clock agreeing with SCC.
            elapsed = max(self.ticks() - monotonic_start, self.wall_time() - wall_start)
            return elapsed < lease.valid_seconds and (
                self.pause_guard is None or self.pause_guard(command.folder_id, None)
            )

        def verify(epoch: str) -> bool:
            observed = self.adapter.read_folder(command.folder_id)
            requires_restart = self.adapter.restart_required()
            final = self.adapter.read_system()
            return (
                observed.paused == command.paused
                and not requires_restart
                and final.device_id == identity.device_id
                and final.source_session_id == epoch
            )

        may_have_sent = False
        observed_paused = None
        status = "rejected"
        try:
            if can_write():
                system = self.adapter.read_system()
                if system.device_id != identity.device_id:
                    raise AdapterError("identity_mismatch")
                if expected_session is not None and system.source_session_id != expected_session:
                    raise AdapterError("session_changed")
                if self.pause_guard and not self.pause_guard(
                    command.folder_id, system.source_session_id
                ):
                    raise AdapterError("write_not_allowed")
                before = self.adapter.read_folder(command.folder_id)
                if before.paused == command.paused:
                    if can_write() and verify(system.source_session_id):
                        status, observed_paused = "unchanged", before.paused
                elif can_write():
                    try:
                        self.adapter.set_paused_guarded(
                            command.folder_id, command.paused, can_write=can_write
                        )
                    except AdapterError as error:
                        may_have_sent = error.write_outcome != "not_applied"
                        raise
                    may_have_sent = True
                    if verify(system.source_session_id):
                        status, observed_paused = "applied", command.paused
                    else:
                        status = "unknown"
        except AdapterError:
            status = "unknown" if may_have_sent else "rejected"
        return wire.AgentReceipt(
            device_id=identity.device_id,
            status=status,
            observed_paused=observed_paused,
            source_session_id=system.source_session_id if observed_paused is not None else None,
        )

    def _send_receipt(self):
        if self.pending_receipt is not None:
            try:
                self.center.receipt(*self.pending_receipt)
            except CenterError as error:
                if error.status != 409:
                    raise
            self.pending_receipt = None

    def poll(self):
        session = self.center.session()
        if session.agent_id != self.profile.agent_id or session.device_id != self.profile.device_id:
            raise CenterError(401)
        self._send_receipt()
        policy = {
            entry.folder_id: entry.allow_pause and entry.folder_id in self.profile.allow_pause
            for entry in session.folders
            if entry.folder_id in self.profile.watch
        }
        file_permissions = {
            entry.folder_id
            for entry in session.folders
            if self.files and entry.allow_files and entry.folder_id in self.files.roots
        }
        heartbeat = self._observe(policy, file_permissions)
        offer = self.center.heartbeat(heartbeat)
        if (
            offer.command is not None
            and heartbeat.observation is not None
            and any(
                row.folder_id == offer.command.folder_id and row.can_pause
                for row in heartbeat.observation.folders
            )
        ):
            try:
                receipt = self._perform(offer.command, heartbeat.observation.source_session_id)
            except CenterError as error:
                if error.status != 409:
                    raise
            else:
                self.pending_receipt = (offer.command.command_id, receipt)
                self._send_receipt()
        if file_permissions and heartbeat.observation is not None:
            self.files.poll()
        if self.files and self.files.config.track:
            allowed = (
                {row.folder_id for row in heartbeat.observation.folders if row.can_verify_files}
                if heartbeat.observation
                else set()
            )
            self.files.scans.poll(self.files, allowed, self.adapter)
        return heartbeat.error or "ok"
