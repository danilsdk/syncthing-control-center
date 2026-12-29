"""Two local endpoints, real journal transactions, deterministic Syncthing responses."""

import json
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest
from app.contracts.interfaces import AdapterError
from app.models import ProvisioningAttempt
from app.provisioning.execute import Journal, Plan, execute, observe
from app.provisioning.preview import Selection
from app.syncthing_adapter.provisioning import LocalEndpoint, ProvisioningAdapter
from app.syncthing_adapter.transport import HttpTransport, Response, WriteAborted
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from .test_client import connection
from .test_provisioning import A, B, C, Instance, device, folder


class Syncthing(Instance):
    def __init__(self, identity):
        super().__init__(identity)
        self.writes = []
        self.before_send = None
        self.lost = False
        self.no_effect = False
        self.after_send = None

    def request(self, method, path, **options):
        if method == "GET":
            return super().request(method, path, **options)
        if self.before_send:
            self.before_send()
        if not options["can_write"]():
            raise WriteAborted()
        data = json.loads(options["body"])
        self.writes.append((method, path, data))
        response = Response(b"", "", self.status["myID"])
        if self.no_effect:
            return response
        if path == "/rest/config/devices":
            assert method == "POST"
            assert not data["autoAcceptFolders"] and not data["introducer"]
            assert data["deviceID"] not in {d["deviceID"] for d in self.devices}
            self.devices.append(data)
        elif path == "/rest/config/folders":
            assert method == "POST" and not self.folders
            Path(data["path"]).mkdir(exist_ok=True)
            self.folders.append(data)
        else:
            assert method == "PATCH" and path == "/rest/config/folders/reports"
            assert set(data) == {"devices"}
            self.folders[0].update(data)
        for f in self.folders:
            for member in f["devices"]:
                member.setdefault("encryptionPassword", "")
        if self.after_send:
            self.after_send()
        if self.lost:
            self.lost = False
            raise AdapterError("timeout", operation="write")
        return response

    def endpoint(self, path, *, writable=True):
        node = uuid4()
        device_id = self.status["myID"]
        adapter = ProvisioningAdapter(
            connection().model_copy(update={"node_id": node, "allow_commands": writable}),
            expected_device_id=device_id,
            transport=self,
        )
        return LocalEndpoint(
            Selection(node_id=node, directory_id=uuid4(), device_id=device_id),
            path,
            adapter,
            lambda _: True,
        )


class Bench:
    def __init__(self, path, engine):
        self.session = sessionmaker(bind=engine, expire_on_commit=False)
        self.one, self.two = Syncthing(A), Syncthing(B)
        self.source = self.one.endpoint(path / "source-private")
        self.target = self.two.endpoint(path / "target-private")
        self.source.directory.mkdir()
        self.plan = self.choose()
        self.approved = self.plan

    def choose(self):
        return Plan(uuid4(), uuid4(), observe(self.source, self.target, "reports"))

    def run(self):
        return execute(
            self.plan,
            self.source,
            self.target,
            Journal(self),
            authorized=lambda plan: plan == self.approved,
        )

    def rows(self):
        with self.session() as db:
            return list(
                db.scalars(select(ProvisioningAttempt).order_by(ProvisioningAttempt.sequence))
            )


@pytest.fixture
def bench(tmp_path):
    engine = create_engine("sqlite://")
    ProvisioningAttempt.__table__.create(engine)
    try:
        yield Bench(tmp_path.resolve(), engine)
    finally:
        engine.dispose()


def test_clean_pair_and_idempotent_resume(bench):
    result = bench.run()
    assert result.status == "verified" and result.completed == result.total == 4
    assert bench.run() == result
    assert len(bench.one.writes) == len(bench.two.writes) == 2
    rows = bench.rows()
    assert [row.action for row in rows] == ["add_device"] * 2 + ["create_folder"] * 2
    for row in rows:
        assert row.status == "verified" and row.verified_digest
        assert row.started_at and row.checked_at
        assert "private" not in row.before_json and "unit-secret-key" not in row.before_json


def test_response_alone_does_not_confirm_a_write(bench):
    bench.one.no_effect = True
    assert bench.run().status == "pending"
    assert [row.status for row in bench.rows()] == ["unknown"]
    assert not bench.two.writes and len(bench.one.writes) == 1
    bench.one.no_effect = False
    assert bench.run().status == "verified"
    assert [row.status for row in bench.rows()] == ["unknown"] + ["verified"] * 4


@pytest.mark.parametrize("stop", [1, 2, 3, 4])
def test_lost_reply_at_every_step_resumes_without_duplicate(bench, stop):
    def interrupt():
        if len(bench.one.writes) + len(bench.two.writes) == stop:
            raise AdapterError("unreachable", operation="write")

    bench.one.after_send = bench.two.after_send = interrupt
    result = bench.run()
    assert result.completed == stop - 1 and result.status == "pending"
    assert bench.rows()[-1].status == "unknown"
    assert bench.run().status == "verified"
    assert len(bench.rows()) == 4 and len(bench.one.writes) == len(bench.two.writes) == 2


def test_crash_after_write_keeps_started_record_and_next_run_reads_first(bench):
    class Interrupted(Exception):
        pass

    def interrupt():
        assert bench.rows()[-1].status == "started"
        raise Interrupted

    bench.one.after_send = interrupt
    with pytest.raises(Interrupted):
        bench.run()
    bench.one.after_send = None
    assert bench.run().status == "verified"
    assert len(bench.rows()) == 4


@pytest.mark.parametrize("reason", ["owner", "device", "permission", "stale", "restart", "sibling"])
def test_approval_is_specific_to_owner_and_local_choices(bench, reason):
    if reason == "owner":
        bench.approved = replace(bench.approved, owner_id=uuid4())
    if reason == "device":
        bench.target = replace(bench.target, authorized=lambda _: False)
    if reason == "permission":
        bench.target = bench.two.endpoint(bench.target.directory, writable=False)
        bench.plan = bench.approved = bench.choose()
    if reason == "stale":
        (bench.source.directory / "added").touch()
    if reason == "restart":
        bench.one.requires_restart = True
    if reason == "sibling":
        bench.target = replace(bench.target, directory=bench.target.directory.with_name("another"))
    assert bench.run().status in {"review", "denied"}
    assert not bench.rows() and not bench.one.writes and not bench.two.writes


def test_revoke_after_connect_or_between_steps_prevents_send(bench):
    def revoke():
        bench.approved = None

    bench.one.before_send = revoke
    assert bench.run().status == "denied"
    assert bench.rows()[0].status == "rejected" and not bench.one.writes
    bench.approved = bench.plan
    bench.one.before_send = None
    bench.one.after_send = revoke
    assert bench.run().status == "denied"
    assert not bench.two.writes


def test_offline_or_changed_second_side_on_resume(bench):
    bench.one.lost = True
    assert bench.run().status == "pending"
    bench.two.closed = True
    assert bench.run().status == "unavailable"
    bench.two.closed = False
    bench.two.folders = [folder(bench.target.directory, B)]
    assert bench.run().status == "review"
    assert len(bench.one.writes) == 1 and not bench.two.writes


def test_changed_owner_cannot_reuse_operation_even_with_fresh_consent(bench):
    bench.two.lost = True
    assert bench.run().status == "pending"
    bench.plan = bench.approved = replace(bench.plan, owner_id=uuid4())
    assert bench.run().status == "review"
    assert len(bench.rows()) == 2


def test_existing_group_keeps_versioning_existing_participants_and_metadata(bench):
    bench.one.devices.append(device(C))
    group = folder(bench.source.directory, A, C)
    group["devices"][1]["introducedBy"] = A
    group["versioning"] = {"type": "simple", "params": {"keep": "5"}}
    group["type"] = "sendonly"
    bench.one.folders.append(group)
    bench.plan = bench.approved = bench.choose()
    assert bench.run().status == "verified"
    assert [row.action for row in bench.rows()][2:] == ["add_member", "create_folder"]
    assert {d["deviceID"] for d in group["devices"]} == {A, B, C}
    assert group["devices"][1]["introducedBy"] == A
    assert group["versioning"]["params"]["keep"] == "5" and group["type"] == "sendonly"


def test_new_membership_between_confirmation_and_write_is_not_overwritten(bench):
    bench.one.folders = [folder(bench.source.directory, A)]
    bench.plan = bench.approved = bench.choose()

    def change():
        bench.one.devices.append(device(C))
        bench.one.folders[0] = folder(bench.source.directory, A, C)

    bench.one.after_send = change
    assert bench.run().status == "review"
    assert bench.rows()[-1].status == "changed"
    assert len(bench.one.writes) == 1 and not bench.two.writes


@pytest.mark.parametrize("change", ["path", "mode", "membership"])
def test_group_changed_during_connect_stops_before_adding_device(bench, change):
    bench.one.devices.append(device(C))
    bench.one.folders = [folder(bench.source.directory, A, C)]
    bench.plan = bench.approved = bench.choose()
    assert bench.plan.reviewed.source.steps[0] == "add_device"

    def edit():
        group = bench.one.folders[0]
        if change == "path":
            group["path"] = str(bench.source.directory.parent / "moved")
        elif change == "mode":
            group["type"] = "sendonly"
        else:
            group["devices"].pop()

    bench.one.before_send = edit
    assert bench.run().status == "review"
    assert not bench.one.writes and not bench.two.writes
    assert [row.status for row in bench.rows()] == ["changed"]
    bench.one.before_send = None
    assert bench.run().status == "review"
    assert not bench.one.writes and not bench.two.writes


@pytest.mark.parametrize("change", ["path", "peer", "restart"])
def test_new_conflict_during_connect_stops_folder_creation(bench, change):
    bench.one.devices.append(device(B))
    bench.two.devices.append(device(A))
    bench.plan = bench.approved = bench.choose()
    assert bench.plan.reviewed.source.steps == ("create_folder",)

    def edit():
        if change == "path":
            bench.one.folders = [dict(folder(bench.source.directory, A), id="another")]
        elif change == "peer":
            bench.one.devices[-1]["paused"] = True
        else:
            bench.one.requires_restart = True

    bench.one.before_send = edit
    assert bench.run().status == "review"
    assert not bench.one.writes and not bench.two.writes
    assert [row.status for row in bench.rows()] == ["changed"]


def test_directory_replaced_while_checking_consent_blocks_write(bench):
    reread = False

    def mark_read(_):
        nonlocal reread
        reread = True

    def connected():
        bench.one.after_read = mark_read

    def approve(_):
        # Rechecking permission can involve another computer.
        if reread:
            path = bench.source.directory
            path.rename(path.with_name("old"))
            path.mkdir()
        return True

    bench.one.before_send = connected
    bench.source = replace(bench.source, authorized=approve)
    assert bench.run().status == "review"
    assert reread and not bench.one.writes and not bench.two.writes


def test_revocation_during_final_read_blocks_post(bench):
    def revoke(_):
        bench.approved = None

    def connected():
        bench.one.after_read = revoke

    bench.one.before_send = connected
    assert bench.run().status == "denied"
    assert not bench.one.writes and not bench.two.writes
    assert [row.status for row in bench.rows()] == ["rejected"]


@pytest.mark.parametrize("change", ["membership", "metadata"])
def test_folder_changed_after_connect_requires_fresh_consent_before_patch(bench, change):
    bench.one.devices.extend([device(B), device(C)])
    bench.two.devices.append(device(A))
    bench.one.folders = [folder(bench.source.directory, A)]
    bench.plan = bench.approved = bench.choose()

    def edit():
        group = folder(bench.source.directory, A, C)
        if change == "metadata":
            group = folder(bench.source.directory, A)
            group["devices"][0]["introducedBy"] = C
        bench.one.folders = [group]

    bench.one.before_send = edit
    assert bench.run().status == "review"
    assert not bench.one.writes and not bench.two.writes
    assert [row.status for row in bench.rows()] == ["changed"]
    bench.one.before_send = None
    assert bench.run().status == "review"
    assert not bench.one.writes
    bench.plan = bench.choose()
    assert bench.run().status == "denied"
    bench.approved = bench.plan
    assert bench.run().status == "verified"
    members = bench.one.folders[0]["devices"]
    if change == "membership":
        assert {d["deviceID"] for d in members} == {A, B, C}
    else:
        assert members[0]["introducedBy"] == C


def test_transport_does_not_permit_arbitrary_or_unguarded_posts():
    transport = HttpTransport(connection())
    with pytest.raises(ValueError):
        transport.request("POST", "/rest/config/devices")
    with pytest.raises(ValueError):
        transport.request("POST", "/rest/config", can_write=lambda: True)
    transport.close()
