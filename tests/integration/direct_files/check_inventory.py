"""Run a private device-only pair without browser listeners or a center file mount."""

import argparse
import hashlib
import json
import os
import shutil
import tempfile
from contextlib import ExitStack
from datetime import datetime, timedelta
from pathlib import Path
from secrets import token_urlsafe
from unittest.mock import patch
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import run_live as live
from app.agents.inventory_protocol import InventoryReport, InventoryRequest
from app.models import DeviceAgent, Folder
from check_goals import verify_upgrade
from sqlalchemy import select

from agent.center import CenterError


def exercise(api, db, stack, nodes, roots, password, browser):
    headers = live.panel_session(api, api.url, password)
    workers = live.devices(api, headers, [None, None], None, nodes, roots, stack, track=True)
    assert all(not worker.files.listening for worker, _ in workers)
    with db.session() as session:
        owner = session.get(DeviceAgent, UUID(workers[0][1]))
        folder = session.scalar(
            select(Folder).where(
                Folder.node_id == owner.node_id, Folder.syncthing_folder_id == live.SHARED
            )
        )
        path = f"/api/direct-files/{folder.id}"
    change = {
        "mode": "device_only",
        "expected_revision": 0,
        "confirm": True,
        "source_agent_id": workers[0][1],
        "members": [{"agent_id": agent_id} for _, agent_id in workers],
    }
    api.request("PUT", path + "/storage", change, headers=headers)

    rule_path = path + "/control"
    required_id = workers[1][0].profile.device_id
    _, empty = api.request("GET", rule_path)
    assert empty == {
        "revision": 0,
        "storage_revision": 1,
        "required_device_ids": [],
        "minutes": None,
    }
    rule = empty | {"required_device_ids": [required_id], "minutes": 45}
    api.request("PUT", rule_path, rule | {"minutes": 0}, headers=headers, expected=422)
    api.request(
        "PUT",
        rule_path,
        rule | {"required_device_ids": ["-".join(["ABCDEFG"] * 8)]},
        headers=headers,
        expected=422,
    )
    _, saved = api.request("PUT", rule_path, rule, headers=headers)
    assert saved == rule | {"revision": 1}
    api.request("PUT", rule_path, rule, headers=headers, expected=409)

    def verify_rule(version, minutes, revision):
        assert version["history_complete"]
        first = version["policy_revisions"][0]
        assert (
            first["origin"] == "rule"
            and first["author_id"]
            and first["recorded_at"] == version["discovered_at"]
        )
        assert first["rule_revision"] == revision
        assert first["required_device_ids"] == [required_id]
        assert version["original_result"] == dict(
            revision=1, status="pending", deadline_at=first["deadline_at"]
        )
        assert [d["device_id"] for d in version["recipients"] if d["required"]] == [required_id]
        assert version["required_evidence"] == "device_bytes"
        assert datetime.fromisoformat(version["deadline_at"]) - datetime.fromisoformat(
            version["discovered_at"]
        ) == timedelta(minutes=minutes)

    def poll():
        for worker, _ in workers:
            assert worker.poll() == "ok"

    def history():
        return api.request("GET", path + "/history")[1]["items"]

    def current():
        return [v for v in history() if not v["ended_at"]]

    name = "copy.txt"
    source, peer = [root / name for root in roots]
    source.write_bytes(b"first")
    poll()
    assert history() == []
    poll()
    assert len(current()) == 1, api.request("GET", path + "/inventory")[1]
    original = current()[0]
    assert original["source"] == "local"
    verify_rule(original, 45, 1)
    assert not any(
        d["content_check"] and d["content_check"]["current"]
        for d in original["recipients"]
        if d["device_id"] == workers[1][0].profile.device_id
    )
    live.exchange(nodes, roots, name, b"first", receivers=(1,))
    live.evidence(api, workers, path + "/history", original["id"], 2)
    assert peer.read_bytes() == b"first"
    print("Device-only file detected, two independent byte checks, no browser listener", flush=True)

    # Manual changes and repeated submits must not replace the first assignment.
    policy_path = path + "/versions/" + original["id"]
    policy = dict(
        required_device_ids=[required_id],
        deadline_at=original["deadline_at"],
        required_evidence="device_bytes",
    )
    api.request("PATCH", policy_path, policy, expected=403)
    edit = policy | {"required_device_ids": [], "deadline_at": None}
    _, changed = api.request("PATCH", policy_path, edit, headers=headers)
    _, repeated = api.request("PATCH", policy_path, edit, headers=headers)
    assert changed["policy_revisions"] == repeated["policy_revisions"]
    rule_revision, manual = changed["policy_revisions"]
    assert manual["origin"] == "manual" and manual["author_id"] == rule_revision["author_id"]
    assert manual["recorded_at"] and manual["rule_revision"] is None
    assert changed["original_result"] == original["original_result"]
    api.request("PATCH", policy_path, policy, headers=headers)
    assert api.request("GET", path + "/history")[1]["summary"]["on_time_ratio"] is None

    # Reconnect with the previous event stream gone. Replacement has the same length.
    api.stop()
    peer.write_bytes(b"other")
    # TCP may keep the previous port in TIME_WAIT. Rebind the test clients only.
    new_port = live.a18.free_port()
    api.env["SCC_ALLOWED_ORIGINS"] = json.dumps([f"http://127.0.0.1:{new_port}"])
    with live.override_api_port(new_port):
        api.start({})
    for worker, _ in workers:
        worker.center.origin = urlsplit(api.url)
        worker.profile = worker.profile.model_copy(update={"center": api.url})
        worker.files.profile = worker.profile
    headers = live.panel_session(api, api.url, password)
    assert api.request("GET", rule_path)[1] == saved
    assert len(current()[0]["policy_revisions"]) == 3
    _, updated = api.request("PUT", rule_path, saved | {"minutes": 60}, headers=headers)
    assert updated["revision"] == 2
    verify_rule(current()[0], 45, 1)
    poll()
    poll()
    state = api.request("GET", path + "/inventory")[1]
    assert state["conflicts"] == [name], state
    assert len(current()) == 1
    # Make the same replacement on both sides without relying on scan timing.
    source.write_bytes(b"other")
    poll()
    poll()
    (latest,) = current()
    assert len(history()) == 2 and latest["previous_id"] == original["id"]
    assert latest["id"] != original["id"]
    verify_rule(latest, 60, 2)
    print("Automatic copy goals survive restart and preserve older deadlines OK", flush=True)
    assert all(
        not d["content_check"] or not d["content_check"]["current"]
        for v in history()
        if v["ended_at"]
        for d in v["recipients"]
    )
    live.evidence(api, workers, path + "/history", latest["id"], 2)
    print("Restart, same-size conflict and new version with independent receipts OK", flush=True)
    for f in (source, peer):
        f.unlink()
    poll()
    assert current()
    poll()
    assert not current() and len(history()) == 2

    # A single rename can carry a link, identical candidates must not be paired arbitrarily.
    for root in roots:
        for old in ("a.txt", "b.txt"):
            (root / old).write_bytes(b"identical")
        (root / "c.txt").write_bytes(b"unique")
        (root / "writing.txt").touch()
    poll()
    poll()
    old_ids = {row["filename"]: row["id"] for row in current()}
    assert len(old_ids) == 3
    for root in roots:
        for old in ("a.txt", "b.txt", "c.txt"):
            (root / old).rename(root / ("new-" + old))
    poll()
    poll()
    changed = {row["filename"]: row["previous_id"] for row in current()}
    assert changed == {"new-a.txt": None, "new-b.txt": None, "new-c.txt": old_ids["c.txt"]}
    for root in roots:
        for f in root.glob("new-*.txt"):
            f.unlink()
        (root / "writing.txt").unlink()
    poll()
    poll()
    assert not current() and len(history()) == 8
    print("Unique and ambiguous renames, independent of a partial file OK", flush=True)

    center = workers[0][0].center
    request = InventoryRequest(folders=(live.SHARED,))
    (plan,) = center.inventory_plans(request)
    report = InventoryReport(
        folder_uuid=plan.folder_uuid, request_id=plan.request_id, status="complete"
    )
    center.report_inventory(report)
    try:
        center.report_inventory(report)
    except CenterError as exc:
        assert exc.status == 404
    else:
        raise AssertionError("Replayed report")
    if browser:
        (stale,) = center.inventory_plans(request)
        cert = live.certificate(live.bench.RUNTIME)
        endpoint = f"https://127.0.0.1:{live.a18.free_port()}"
        change["expected_revision"] = 1
        change["members"][0]["browser_origin"] = endpoint
        first = workers[0][0]
        first.files = live.DeviceFiles(
            first.profile,
            live.LocalFiles(
                roots={live.SHARED: roots[0]},
                track=(live.SHARED,),
                browser={"origin": endpoint, "certificate": cert[0], "private_key": cert[1]},
            ),
            center,
        )
        stack.enter_context(live.listener(first.files))
        api.request("PUT", path + "/storage", change, headers=headers)
        _, reset = api.request("GET", rule_path)
        assert not reset["required_device_ids"] and reset["storage_revision"] == 2
        api.request("PUT", rule_path, updated, headers=headers, expected=409)
        api.request("PUT", rule_path, updated | {"storage_revision": 2}, headers=headers)
        try:
            center.report_inventory(report.model_copy(update={"request_id": stale.request_id}))
        except CenterError as exc:
            assert exc.status == 404
        else:
            raise AssertionError("Previous storage revision accepted")
        poll()
        data = b"direct publication"
        _, ticket = api.request(
            "POST",
            path + "/uploads",
            {
                "name": "report.txt",
                "size": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
            },
            headers=headers,
        )
        finish = center.finish_transfer

        def interleaved(use):
            # Two normal directory scans after the disk write but before the web receipt.
            poll()
            poll()
            assert not current()
            finish(use)

        with patch.object(center, "finish_transfer", side_effect=interleaved) as called:
            response = live.playwright(api.url, cert[2], ticket, data.decode())
            assert response["status"] == 204
            assert called.call_count == 1
        poll()
        poll()
        (web,) = current()
        assert web["source"] == "web" and web["id"] == ticket["version_id"]
        assert len(history()) == 9
        verify_rule(web, 60, 3)
        print("Chromium PUT racing two scans, single web version and revision check OK", flush=True)

    (plan,) = center.inventory_plans(request)
    api.request("POST", f"/api/agents/{workers[0][1]}/revoke", headers=headers)
    try:
        center.report_inventory(report.model_copy(update={"request_id": plan.request_id}))
    except CenterError as exc:
        assert exc.status == 401
    else:
        raise AssertionError("Report after revocation")
    print("Deletion after two scans, replay and revocation OK", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin", required=True, type=Path)
    parser.add_argument("--syncthing", required=True, type=Path)
    parser.add_argument("--browser", action="store_true")
    args = parser.parse_args()
    os.chdir(live.ROOT)
    with ExitStack() as stack:
        # Windows initdb runs with a restricted token and needs the user's inherited ACL.
        directory = Path(tempfile.gettempdir()).resolve() / ("scc-a24-live-" + uuid4().hex)
        directory.mkdir(mode=0o777 if os.name == "nt" else 0o700)
        stack.callback(shutil.rmtree, directory)
        live.prepare_bench(directory, args.syncthing.resolve())
        live.bench.NODES = live.bench.NODES[1:3]
        stack.enter_context(live.bench.operation_lock())
        stack.callback(live.stop_bench)
        nodes = [live.bench.BenchClient(row) for row in live.bench.start()["nodes"]]
        roots = [Path(node.node["home"]) / "data" / live.SHARED for node in nodes]
        port = live.a18.free_port()
        environment = {
            **{k: v for k, v in os.environ.items() if not k.startswith("SCC_")},
            "SCC_ENVIRONMENT": "test",
            "SCC_SESSION_SECRET": token_urlsafe(32),
            "SCC_FILE_TARGETS": "{}",
            "SCC_ALLOWED_ORIGINS": json.dumps([f"http://127.0.0.1:{port}"]),
        }
        db = stack.enter_context(live.a18.private_database(args.pg_bin, directory, environment))
        stack.callback(db.close)
        verify_upgrade(db)
        password = token_urlsafe(24)
        live.create_administrator(db, "admin", password)
        api = live.Api(environment)
        stack.callback(api.stop)
        with live.override_api_port(port):
            api.start({})
        exercise(api, db, stack, nodes, roots, password, args.browser)


if __name__ == "__main__":
    main()
