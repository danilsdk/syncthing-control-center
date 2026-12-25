"""A29. Run against two disposable Syncthing processes from an unpacked SCC kit."""

import argparse
import sys
import tempfile
from contextlib import ExitStack
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "tests/integration/pairing")]

from app.provisioning.preview import Selection, inspect_local, preview  # noqa: E402
from app.registry.resolver import configured_connection  # noqa: E402
from app.syncthing_adapter import HttpSyncthingAdapter  # noqa: E402
from check_pairing import with_folder  # noqa: E402


def start(stack, home):
    from local_syncthing import LocalSyncthing

    service = LocalSyncthing(home, isolated=True)
    stack.callback(service.close)
    service.prepare("managed")
    node_id = uuid4()
    connection = configured_connection(service.settings, node_id)
    identity = service.settings.expected_device_id
    assert not connection.allow_commands
    adapter = HttpSyncthingAdapter(connection, expected_device_id=identity)
    stack.callback(adapter.close)
    return adapter, Selection(node_id=node_id, device_id=identity, directory_id=uuid4())


def check(package, work):
    # A27 and A28 create only temporary, loopback-only profiles.
    left, right = work / "one", work / "two"
    right.mkdir()
    with_folder(package, left)
    source = left / "fixture"
    target = right / "Копия отчётов"
    original = source / "fixture.txt"
    original.write_bytes(b"source")
    with ExitStack() as stack:
        one, a = start(stack, left)
        two, b = start(stack, right)
        assert a.device_id != b.device_id

        def plan(folder_id, path):
            return preview(
                inspect_local(one.local_inventory(), a, b, folder_id, path),
                inspect_local(two.local_inventory(), b, a, folder_id, target),
            )

        existing = plan("pair-fixture", source)
        assert not existing.blocked and existing.source.members == (a.device_id,)
        assert existing.source.steps == ("add_device", "add_member")
        assert existing.target.steps == ("add_device", "create_folder")
        assert not existing.needs_review(plan("pair-fixture", source))
        assert not target.exists()
        assert "path_in_use" in plan("new-group", source).source.conflicts
        assert "folder_id_in_use" in plan("pair-fixture", left / "other").source.conflicts
        clean = plan("new-group", left / "new")
        assert not clean.blocked and clean.source.steps == clean.target.steps
        assert not (left / "new").exists()

        target.mkdir()
        other = target / "fixture.txt"
        other.write_bytes(b"target")
        changed = plan("pair-fixture", source)
        assert changed.target.warnings == ("nonempty_directory",)
        assert existing.needs_review(changed)
        assert original.read_bytes() == b"source" and other.read_bytes() == b"target"
        assert not two.local_inventory().folders
        assert len(one.local_inventory().folders) == 1
        assert len(one.local_inventory().devices) == len(two.local_inventory().devices) == 1
        print("Two local profiles: new and existing groups, collision, recheck, no writes OK")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    args = parser.parse_args()
    kit = args.package.resolve(strict=True)
    sys.path.extend(str(path) for path in (kit, kit / "library", kit / "tls"))
    with tempfile.TemporaryDirectory(prefix="scc-a29-") as directory:
        check(kit, Path(directory).resolve())
