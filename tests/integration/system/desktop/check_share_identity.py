"""A49 / #82: share preview versus new directories and a changed Syncthing mode."""

import argparse
import os
import shutil
import sys
import tempfile
import xml.etree.ElementTree as ET
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "tests/integration/provisioning"))

from check_apply import (  # noqa: E402
    Journal,
    Plan,
    ProvisioningAdapter,
    attempts,
    configured_connection,
    database,
    execute,
    observe,
    start,
    with_folder,
)

FOLDER = "pair-fixture"


def check(kit, work):
    left, right = work / "one", work / "two"
    with_folder(kit, left)
    from local_syncthing import LocalSyncthing

    marker = left / "fixture" / "sample.txt"
    marker.write_bytes(b"demo")
    target = right / "empty"
    target.mkdir(parents=True)
    with ExitStack() as stack:
        db = database(stack, work / "pg")
        b = replace(start(stack, right), directory=target)
        with ExitStack() as sender:
            a = replace(start(sender, left), directory=left / "fixture")
            initial = observe(a, b, FOLDER)
            assert not initial.blocked and initial.source.mode == "sendreceive"
            plan = Plan(uuid4(), uuid4(), initial)

            def refused(src, dst):
                result = execute(plan, src, dst, Journal(db), authorized=lambda p: p == plan)
                assert result.status == "review" and result.completed == 0
                assert not attempts(db, plan)
                assert b.selection.device_id not in src.adapter.local_inventory().devices
                assert a.selection.device_id not in dst.adapter.local_inventory().devices
                assert not dst.adapter.local_inventory().folders
                assert marker.read_bytes() == b"demo" and not any(target.iterdir())

            # A different path must invalidate consent even for another empty directory.
            other = right / "other"
            other.mkdir()
            moved = replace(b, directory=other)
            assert initial.needs_review(observe(a, moved, FOLDER))
            refused(a, moved)
            assert not any(other.iterdir())
            # Replace the directory while retaining its name and both service sessions.
            original = right / "original"
            target.rename(original)
            target.mkdir()
            fresh = observe(a, b, FOLDER)
            assert initial.source == fresh.source
            assert initial.target.directory != fresh.target.directory
            assert replace(initial.target, directory=fresh.target.directory) == fresh.target
            refused(a, b)
            assert not any(original.iterdir())
            print("PASS alternate path and replacement under the same name", flush=True)
            plan = Plan(uuid4(), uuid4(), fresh)

        # Only the stopped private fixture changes. Bind its original identity and check
        # the direction conflict separately from the service restart.
        config = left / "local-sync/config.xml"
        doc = ET.parse(config)
        doc.find("folder[@id='pair-fixture']").set("type", "receiveonly")
        doc.write(config, encoding="utf-8")
        service = LocalSyncthing(left, isolated=True)
        stack.callback(service.close)
        service.prepare("managed")
        assert service.settings.expected_device_id == a.selection.device_id
        link = configured_connection(service.settings, a.selection.node_id)
        adapter = ProvisioningAdapter(
            link.model_copy(update={"allow_commands": True}),
            expected_device_id=a.selection.device_id,
        )
        stack.callback(adapter.close)
        resumed = replace(a, adapter=adapter)
        now = observe(resumed, b, FOLDER)
        assert now.source.mode == "receiveonly" and "direction" in now.conflicts
        assert now.blocked and plan.reviewed.needs_review(now)
        refused(resumed, b)
        print("PASS direction conflict on restart, no device registrations or writes", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kit", type=Path)
    if not __debug__:
        parser.error("Assertions required")
    package = parser.parse_args().kit.resolve(strict=True)
    sys.path.extend(str(p) for p in (package, package / "library", package / "tls"))
    root = Path(tempfile.gettempdir()).resolve() / ("scc-share-check-" + uuid4().hex)
    root.mkdir(mode=0o777 if os.name == "nt" else 0o700)
    try:
        check(package, root)
    finally:
        if not any(root.rglob("postmaster.pid")):
            shutil.rmtree(root)
