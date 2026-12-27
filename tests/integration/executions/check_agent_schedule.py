"""Check B24 with two isolated Syncthing processes and PostgreSQL. No direct connections."""

# ruff: noqa: E402
import json
import subprocess
import sys
from datetime import timedelta
from pathlib import Path
from secrets import token_urlsafe
from time import sleep
from unittest.mock import patch
from uuid import UUID, uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "direct_files"))
import check_inventory as bench
from app.config import Settings
from app.contracts.locks import AdvisoryLocks
from app.models import CommandExecution, DeviceAgentCommand
from app.reconciliation.service import ReconciliationService
from sqlalchemy import select

from agent.center import CenterError

live = bench.live


def exercise(api, db, stack, nodes, roots, password, browser):
    headers = live.panel_session(api, api.url, password)
    clock = live.SystemClock()
    locks = AdvisoryLocks(db.engine)
    settings = Settings(connections={})

    def call(method, path, body=None, expected=200):
        return api.request(method, "/api/" + path, body, headers=headers, expected=expected)[1]

    def enroll(node, allow):
        config = live.connection(node)
        device = config["expected_device_id"]
        grant = call(
            "POST",
            "agents",
            {
                "display_name": node.node["name"],
                "device_id": device,
                "folders": [{"folder_id": live.SHARED, "allow_pause": allow}],
            },
            201,
        )
        secret = token_urlsafe(32)
        profile = live.Profile(
            agent_id=UUID(grant["agent_id"]),
            device_id=device,
            credential=secret,
            center=api.url,
            loopback_http=True,
            syncthing_url=config["base_url"],
            syncthing_key=config["api_key"],
            watch=(live.SHARED,),
            allow_pause=(live.SHARED,) if allow else (),
        )
        center = live.Center(profile)
        center.claim(grant["invitation"], profile.agent_id, device)
        status = call(
            "POST",
            f"agents/{profile.agent_id}/confirm",
            {"fingerprint": live.token_digest(secret)[:16]},
        )
        adapter = live.HttpSyncthingAdapter(profile.connection(), expected_device_id=device)
        stack.callback(adapter.close)
        worker = live.Worker(profile, center, adapter)
        assert worker.poll() == "ok"
        (folder,) = call("GET", f"nodes/{status['node_id']}/folders")["items"]
        assert folder["agent_access"]["can_pause"] is allow
        return worker, folder["id"]

    device, folder = enroll(nodes[0], True)
    peer, other = enroll(nodes[1], False)
    assert all(n["via_agent"] for n in call("GET", "nodes")["items"])

    def reconcile(at=None):
        class Clock:
            def now_utc(self):
                return at or clock.now_utc()

        # A new worker instance on every pass; a second concurrent executor is never created.
        with locks.worker() as singleton:
            return ReconciliationService(
                db, None, Clock(), locks, singleton.ensure_held, settings=settings
            ).run_once()

    def attempts():
        with db.session() as session:
            return [
                (row.id, row.status, row.error_code)
                for row in session.scalars(
                    select(CommandExecution).order_by(CommandExecution.created_at)
                )
            ]

    def confirm(paused, count):
        assert device.poll() == "ok"
        assert device.adapter.read_folder(live.SHARED).paused is paused
        assert not peer.adapter.read_folder(live.SHARED).paused
        reconcile()
        assert attempts()[-1][1] == "pending"  # pre-write heartbeat cannot confirm
        assert device.poll() == "ok"
        reconcile()
        rows = attempts()
        assert len(rows) == count and rows[-1][1] == "applied", rows
        status = call("GET", f"executions/{rows[-1][0]}")
        assert status["observed_paused"] is paused and status["restart_required"] is False
        assert status["source_session_id"] and status["verified_at"]
        with db.session() as session:
            command = session.get(DeviceAgentCommand, (device.profile.agent_id, rows[-1][0]))
            assert command.status == "applied"

    now = clock.now_utc()
    payload = {
        "folder_id": folder,
        "timezone": "UTC",
        "enabled": True,
        "days_of_week": list(range(1, 8)),
        "start_time": (now + timedelta(minutes=20)).strftime("%H:%M"),
        "end_time": (now + timedelta(minutes=40)).strftime("%H:%M"),
    }
    call("POST", "rules", payload | {"folder_id": other}, 403)
    call(
        "POST",
        "executions/manual",
        {
            "folder_id": other,
            "idempotency_key": str(uuid4()),
            "mode": "set",
            "desired_paused": True,
        },
        403,
    )
    rule = call("POST", "rules", payload, 201)
    path = "rules/" + rule["id"]
    reconcile()
    assert len(attempts()) == 1 and attempts()[0][1] == "pending", attempts()
    # Disable between offer and pickup. A resumed worker must not apply the old goal.
    call("PATCH", path, {"expected_version": 1, "enabled": False})
    assert device.poll() == "ok"
    reconcile()
    assert attempts()[0][1] == "cancelled" and not device.adapter.read_folder(live.SHARED).paused
    rule = call("PATCH", path, {"expected_version": 2, "enabled": True})
    reconcile()
    reconcile()
    confirm(True, 2)
    print(
        "Agent-only pause, read-only peer, cancelled stale offer and worker restart OK", flush=True
    )

    expiry = clock.now_utc() + timedelta(seconds=12)
    if browser:
        expiry = (clock.now_utc() + timedelta(seconds=90)).replace(second=0, microsecond=0)
    override = {
        "folder_id": folder,
        "mode": "override",
        "desired_paused": False,
        "rule_id": rule["id"],
        "expected_version": rule["version"],
        "idempotency_key": str(uuid4()),
        "expires_at": expiry.isoformat().replace("+00:00", "Z"),
    }
    if browser:
        script = Path(__file__).resolve().parents[2] / "e2e/ui/agent-schedules/panel.cjs"
        result = subprocess.run(
            ["node", str(script)],
            cwd=live.ROOT,
            timeout=40,
            check=True,
            text=True,
            stdout=subprocess.PIPE,
            input=json.dumps(
                {
                    "origin": api.url,
                    "password": password,
                    "folder": folder,
                    "expiry": override["expires_at"],
                }
            ),
        )
        accepted = json.loads(result.stdout)
        request = accepted["request"]
        assert request == override | {
            "idempotency_key": request["idempotency_key"],
            "expires_at": expiry.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        }
        override = request
        print(
            "Chromium submitted the override, showed pending and closed before dispatch", flush=True
        )
    else:
        accepted = call("POST", "executions/manual", override, 202)
    assert call("POST", "executions/manual", override)["id"] == accepted["id"]
    reconcile()
    confirm(False, 3)
    while (remaining := (expiry - clock.now_utc()).total_seconds()) > 0:
        sleep(min(5, remaining))
        assert device.poll() == "ok"
        reconcile()
    reconcile()
    confirm(True, 4)
    print(
        "Single manual override, fresh receipt and automatic return to current window OK",
        flush=True,
    )

    # Abrupt loss of the process after the write, before the center receives its proof.
    rule = call("GET", path)
    call(
        "PATCH",
        path,
        {
            "expected_version": rule["version"],
            "start_time": (now - timedelta(minutes=20)).strftime("%H:%M"),
        },
    )
    reconcile()
    with patch.object(device.center, "receipt", side_effect=CenterError()):
        try:
            device.poll()
        except CenterError:
            pass
        else:
            raise AssertionError("Expected an interrupted receipt")
    assert not device.adapter.read_folder(live.SHARED).paused
    device = live.Worker(device.profile, device.center, device.adapter)
    assert device.poll() == "ok"
    reconcile(clock.now_utc() + timedelta(seconds=95))
    assert attempts()[-1][1] == "unknown", attempts()
    assert device.poll() == "ok"
    reconcile()
    assert len(attempts()) == 5, attempts()
    rule = call("GET", path)
    call("PATCH", path, {"expected_version": rule["version"], "start_time": payload["start_time"]})
    call("POST", f"agents/{device.profile.agent_id}/revoke")
    reconcile()
    assert len(attempts()) == 5
    assert not peer.adapter.read_folder(live.SHARED).paused
    print(
        "Lost receipt, unknown after restart, no replay, revocation and control folder OK",
        flush=True,
    )


if __name__ == "__main__":
    with patch.object(bench, "exercise", exercise):
        bench.main()
