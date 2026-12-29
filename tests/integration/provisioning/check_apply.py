"""Private A29 bench. Two loopback-only Syncthing processes and one disposable PostgreSQL."""

import argparse
import os
import shutil
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from contextlib import ExitStack, closing
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

from alembic import command
from alembic.config import Config
from sqlalchemy import select, text

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "tests/integration/pairing")]

from app.contracts.interfaces import AdapterError  # noqa: E402
from app.db import Database  # noqa: E402
from app.models import ProvisioningAttempt  # noqa: E402
from app.provisioning.execute import Journal, Plan, execute, observe  # noqa: E402
from app.provisioning.preview import Selection  # noqa: E402
from app.registry.resolver import configured_connection  # noqa: E402
from app.syncthing_adapter.provisioning import LocalEndpoint, ProvisioningAdapter  # noqa: E402
from check_pairing import with_folder  # noqa: E402


def start(stack, home):
    from local_syncthing import LocalSyncthing

    service = LocalSyncthing(home, isolated=True)
    stack.callback(service.close)
    service.prepare("managed")
    node_id = uuid4()
    connection = configured_connection(service.settings, node_id)
    assert not connection.allow_commands
    # Only this disposable bench grants write access. Never change the saved profile.
    connection = connection.model_copy(update={"allow_commands": True})
    identity = service.settings.expected_device_id
    adapter = ProvisioningAdapter(connection, expected_device_id=identity)
    stack.callback(adapter.close)
    return LocalEndpoint(
        Selection(node_id=node_id, device_id=identity, directory_id=uuid4()),
        home / "new",
        adapter,
        lambda side: side.selection.node_id == node_id,
    )


def database(stack, home):
    from local_stack import Cluster

    home.mkdir()
    cluster = Cluster(home)
    stack.callback(cluster.stop)
    settings = cluster.start("http://127.0.0.1:12345")
    db = Database(settings)
    stack.callback(db.close)
    cfg = Config()
    cfg.set_main_option("script_location", str(ROOT / "backend/migrations").replace("%", "%%"))
    with db.engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "a230_agent_registry")
        prior = uuid4()
        conn.execute(
            text(
                "INSERT INTO managed_nodes (id, display_name, connection_ref) "
                "VALUES (:id, 'Demo', 'test-legacy')"
            ),
            {"id": prior},
        )
        command.upgrade(cfg, "head")
        command.check(cfg)
        command.downgrade(cfg, "a230_agent_registry")
        command.upgrade(cfg, "head")
        assert (
            conn.scalar(
                text("SELECT display_name FROM managed_nodes WHERE id = :id"), {"id": prior}
            )
            == "Demo"
        )
    db.check_ready()
    return db


def attempts(db, plan):
    with db.session() as session:
        return list(
            session.scalars(
                select(ProvisioningAttempt)
                .where(ProvisioningAttempt.operation_id == plan.operation_id)
                .order_by(ProvisioningAttempt.sequence)
            )
        )


def add_existing_policy(package, left, work):
    # Register a known, offline device. Each test adds it to the group during review.
    import local_syncthing as st

    binary = st.verified_binary(package)
    unused = work / "inactive"
    st.initialize(binary, unused, True)
    peer = st.connection(binary, unused, None).expected_device_id
    config = left / "local-sync/config.xml"
    doc = ET.parse(config)
    root = doc.getroot()
    other = ET.SubElement(root, "device", id=peer, name="Inactive fixture")
    ET.SubElement(other, "address").text = "dynamic"
    folder = root.find("folder")
    version = folder.find("versioning")
    if version is None:
        version = ET.SubElement(folder, "versioning")
    version.set("type", "simple")
    ET.SubElement(version, "param", key="keep", val="4")
    doc.write(config, encoding="utf-8")
    return peer


def check_concurrent_member(package, db, left, a, b, previous):
    """A second authorized client adds the inactive member before the first POST."""
    import local_syncthing as st

    source = replace(
        a,
        directory=left / "fixture",
        selection=a.selection.model_copy(update={"directory_id": uuid4()}),
    )
    other = Selection(node_id=uuid4(), directory_id=uuid4(), device_id=previous)
    addition = source.observe(other, "pair-fixture")
    assert addition.steps == ("add_member",) and not addition.conflicts

    def add_member():
        source.send(addition, lambda: True)

    settings = st.connection(st.verified_binary(package), left / "local-sync", None)
    link = configured_connection(settings, source.selection.node_id)
    with closing(
        ProvisioningAdapter(
            link.model_copy(update={"allow_commands": True}),
            expected_device_id=source.selection.device_id,
            authorize_write=add_member,
        )
    ) as adapter:
        stale = replace(source, adapter=adapter)
        plan = Plan(uuid4(), uuid4(), observe(stale, b, "pair-fixture"))
        assert plan.reviewed.source.steps[0] == "add_device"
        result = execute(plan, stale, b, Journal(db), authorized=lambda p: p == plan)
        assert result.status == "review" and result.completed == 0
        assert [x.status for x in attempts(db, plan)] == ["changed"]
    assert set(source.observe(other, "pair-fixture").members) == {previous, a.selection.device_id}
    assert b.selection.device_id not in a.adapter.local_inventory().devices
    assert a.selection.device_id not in b.adapter.local_inventory().devices
    print("Concurrent membership change blocked both device registrations", flush=True)


def local_route(home, neighbor, peer):
    # Discovery, relays, NAT and announcements are disabled in this closed test.
    # After shutdown supply only the loopback route, never change folder/device membership.
    config = home / "local-sync/config.xml"
    doc = ET.parse(config)
    address = ET.parse(neighbor / "local-sync/config.xml").findtext("options/listenAddress")
    assert address.startswith("tcp://127.0.0.1:")
    devices = doc.findall("device")
    matches = [device for device in devices if device.get("id") == peer]
    assert len(matches) == 1
    matches[0].find("address").text = address
    doc.write(config, encoding="utf-8")


def run(package, work):
    left, right = work / "one", work / "two"
    with_folder(package, left)
    previous = add_existing_policy(package, left, work)
    right.mkdir()
    (left / "new").mkdir()
    (left / "new/demo.txt").write_bytes(b"first safe copy")
    (left / "fixture/.stignore").write_text("private.txt\n", encoding="utf-8")
    (left / "fixture/private.txt").write_bytes(b"excluded")
    (left / "fixture/visible.txt").write_bytes(b"kept")
    with ExitStack() as stack:
        db = database(stack, work / "pg")
        with ExitStack() as active:
            a, b = start(active, left), start(active, right)
            check_concurrent_member(package, db, left, a, b, previous)
            plan = Plan(uuid4(), uuid4(), observe(a, b, "a29-group"))
            assert not plan.reviewed.blocked and not b.directory.exists()
            assert execute(plan, a, b, Journal(db), authorized=lambda _: False).status == "denied"
            assert not attempts(db, plan)
            original = a.adapter.send_step

            def drop_reply(*args):
                original(*args)
                raise AdapterError("timeout", operation="write")

            a.adapter.send_step = drop_reply
            result = execute(plan, a, b, Journal(db), authorized=lambda p: p == plan)
            print("Lost write response", result, flush=True)
            assert result.status == "pending" and result.completed == 0
            assert len(attempts(db, plan)) == 1 and attempts(db, plan)[0].status == "unknown"
            a.adapter.send_step = original
            result = execute(plan, a, b, Journal(db), authorized=lambda p: p == plan)
            print("Resumed", result, [(x.action, x.status) for x in attempts(db, plan)], flush=True)
            assert result.status == "verified" and result.completed == 4
            assert execute(plan, a, b, Journal(db), authorized=lambda p: p == plan) == result
            rows = attempts(db, plan)
            assert len(rows) == 4 and all(x.status == "verified" for x in rows)
            assert all(
                "demo.txt" not in x.before_json and "local-sync" not in x.before_json for x in rows
            )
            assert len(a.adapter.local_inventory().devices) == 3
            assert len(b.adapter.local_inventory().devices) == 2

            def select_folder(endpoint, directory):
                return replace(
                    endpoint,
                    directory=directory,
                    selection=endpoint.selection.model_copy(update={"directory_id": uuid4()}),
                )

            a, b = select_folder(a, left / "fixture"), select_folder(b, right / "copy")
            changed = Plan(uuid4(), uuid4(), observe(a, b, "pair-fixture"))
            b.directory.mkdir()
            (b.directory / "another.txt").write_bytes(b"other")
            assert (
                execute(changed, a, b, Journal(db), authorized=lambda p: p == changed).status
                == "review"
            )
            assert not attempts(db, changed)
            existing = Plan(uuid4(), uuid4(), observe(a, b, "pair-fixture"))
            assert "nonempty_directory" in existing.reviewed.target.warnings
            assert "other_members" in existing.reviewed.source.warnings
            result = execute(existing, a, b, Journal(db), authorized=lambda p: p == existing)
            print("Existing folder", result, flush=True)
            assert result.status == "verified" and result.completed == 2
            assert len(attempts(db, existing)) == 2
            assert (
                len(a.adapter.local_inventory().folders)
                == len(b.adapter.local_inventory().folders)
                == 2
            )
            assert not a.adapter.restart_required() and not b.adapter.restart_required()
        completed = ET.parse(left / "local-sync/config.xml").find("folder[@id='pair-fixture']")
        assert {d.get("id") for d in completed.findall("device")} == {
            a.selection.device_id,
            b.selection.device_id,
            previous,
        }
        version = completed.find("versioning")
        assert version.get("type") == "simple"
        assert version.find("param[@key='keep']").get("val") == "4"
        print("Existing member and versioning policy preserved")
        local_route(left, right, b.selection.device_id)
        local_route(right, left, a.selection.device_id)
        with ExitStack() as active:
            start(active, left)
            start(active, right)
            expected = {
                right / "new/demo.txt": b"first safe copy",
                right / "copy/visible.txt": b"kept",
                left / "fixture/another.txt": b"other",
            }
            deadline = time.monotonic() + 70
            while not all(p.is_file() and p.read_bytes() == data for p, data in expected.items()):
                if time.monotonic() > deadline:
                    raise RuntimeError("Demo copies not confirmed")
                time.sleep(0.25)
            assert (left / "fixture/.stignore").read_text(encoding="utf-8") == "private.txt\n"
            assert not (right / "copy/private.txt").exists()
            print("Three files verified on loopback and ignore policy preserved")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    kit = parser.parse_args().package.resolve(strict=True)
    sys.path.extend(str(path) for path in (kit, kit / "library", kit / "tls"))
    # The non-elevated initdb process needs the user's inherited temporary ACL.
    work = Path(tempfile.gettempdir()).resolve() / ("scc-a29-" + uuid4().hex)
    work.mkdir(mode=0o777 if os.name == "nt" else 0o700)
    try:
        run(kit, work)
    finally:
        shutil.rmtree(work)
