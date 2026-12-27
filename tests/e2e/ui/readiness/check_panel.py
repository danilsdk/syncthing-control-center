"""Exercise the built UI against the disposable A24 pair with no server file mount."""

import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch
from uuid import UUID

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2] / "integration/direct_files"))
import check_inventory as bench  # noqa: E402

live = bench.live


def exercise(api, db, stack, nodes, roots, password, browser):
    headers = live.panel_session(api, api.url, password)
    workers = live.devices(api, headers, [None, None], None, nodes, roots, stack, track=True)
    with db.session() as session:
        owner = session.get(bench.DeviceAgent, UUID(workers[0][1]))
        folder = session.scalar(
            bench.select(bench.Folder).where(
                bench.Folder.node_id == owner.node_id,
                bench.Folder.syncthing_folder_id == live.SHARED,
            )
        )
        folder_id = str(folder.id)
    path = f"/api/direct-files/{folder_id}"
    change = {
        "mode": "device_only",
        "expected_revision": 0,
        "confirm": True,
        "source_agent_id": workers[0][1],
        "members": [{"agent_id": agent_id} for _, agent_id in workers],
    }
    api.request("PUT", path + "/storage", change, headers=headers)
    fingerprint = None

    def panel(action):
        subprocess.run(
            ["node", str(HERE / "panel.cjs")],
            cwd=HERE.parents[3],
            timeout=50,
            check=True,
            text=True,
            input=json.dumps(
                {
                    "origin": api.url,
                    "password": password,
                    "folder": folder_id,
                    "peer": workers[1][0].profile.device_id[-7:],
                    "action": action,
                    "certificate": fingerprint,
                }
            ),
        )

    def poll():
        for worker, _ in workers:
            assert worker.poll() == "ok"

    def verify(source, data):
        poll()
        poll()
        _, history = api.request("GET", path + "/history")
        (item,) = [row for row in history["items"] if row["source"] == source]
        assert item["deadline_at"] is not None
        assert [r["device_id"] for r in item["recipients"] if r["required"]] == [
            workers[1][0].profile.device_id
        ]
        live.exchange(nodes, roots, item["filename"], data, receivers=(1,))
        live.evidence(api, workers, path + "/history", item["id"], 2)
        poll()
        poll()
        panel(source)
        _, after = api.request("GET", path + "/history")
        assert [r["id"] for r in after["items"] if r["source"] == source] == [item["id"]]
        saved = next(row for row in after["items"] if row["id"] == item["id"])
        first, edit = saved["policy_revisions"]
        assert first["deadline_at"] == item["deadline_at"] != edit["deadline_at"]
        assert saved["deadline_at"] == edit["deadline_at"]
        assert saved["original_result"] == item["original_result"]
        print(f"{source} version, retained rule, two proofs and manual edit after reload OK")

    assert all(not worker.files.listening for worker, _ in workers)
    panel("configure")
    (roots[0] / "on-disk.txt").write_bytes(b"ordinary file")
    verify("local", b"ordinary file")
    if browser:
        cert = live.certificate(live.bench.RUNTIME)
        fingerprint = cert[2]
        endpoint = f"https://127.0.0.1:{live.a18.free_port()}"
        first = workers[0][0]
        first.files = live.DeviceFiles(
            first.profile,
            live.LocalFiles(
                roots={live.SHARED: roots[0]},
                track=(live.SHARED,),
                browser={
                    "origin": endpoint,
                    "certificate": cert[0],
                    "private_key": cert[1],
                },
            ),
            first.center,
        )
        stack.enter_context(live.listener(first.files))
        change["expected_revision"] = 1
        change["members"][0]["browser_origin"] = endpoint
        api.request("PUT", path + "/storage", change, headers=headers)
        poll()
        panel("upload")
        verify("web", b"from chromium")


if __name__ == "__main__":
    # Reuse the isolated stand lifecycle. All API and agent calls are real.
    with patch.object(bench, "exercise", exercise):
        bench.main()
