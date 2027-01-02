"""Signed offline kits. The original executable remains the stable entry point."""

import asyncio
import errno
import hashlib
import json
import os
import re
import shutil
import stat
import struct
import subprocess
import tempfile
import time
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from maintenance import Maintenance, check, digest, present
from recovery import RESERVE, NoSpace, Switch, confirm_ready, inspect, private_dir

LIMIT = 384 * 1024**2
INDEX_LIMIT = 16 * 1024**2
CHANNEL = "library/desktop/channel.py"
PYTHON = "python/pythonw.exe" if os.name == "nt" else "python/bin/python3.12"


def compatible(current, target):
    """The .scc channel replaces only a compatible core, never a native host."""
    desktop = CHANNEL in current["files"]
    if desktop and CHANNEL not in target["files"]:
        return False
    expected = {"kind": "core", "profile": 1, "protocol": 1, "host": 1}
    for manifest in (current, target):
        if "compatibility" in manifest:
            metadata = manifest["compatibility"]
            if not isinstance(metadata, dict) or set(metadata) != set(expected):
                return False
            if any(
                type(metadata[k]) is not type(v) or metadata[k] != v for k, v in expected.items()
            ):
                return False
            if CHANNEL not in manifest["files"]:
                return False
    return "compatibility" not in current or "compatibility" in target


def verify_manifest(current, raw, signature, *, newer):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    authority = current["updates"]
    Ed25519PublicKey.from_public_bytes(bytes.fromhex(authority["publisher"])).verify(signature, raw)
    target = json.loads(raw)
    if (
        target["updates"]["publisher"] != authority["publisher"]
        or type(target["updates"]["sequence"]) is not int
        or (newer and target["updates"]["sequence"] <= authority["sequence"])
        or any(current[k] != target[k] for k in ("arch", "platform"))
        or not compatible(current, target)
        or current["versions"]["postgres"].split()[-1].split(".")[0]
        != target["versions"]["postgres"].split()[-1].split(".")[0]
        or not {PYTHON, "launcher.py", "update.py", "ui/index.html", "tls/cryptography/__init__.py"}
        <= target["files"].keys()
        or ("syncthing" in current["versions"] and "syncthing" not in target["versions"])
    ):
        raise ValueError("Incompatible update")
    return target


def safe(name):
    parts = name.split("/")
    return all(
        part
        and part not in {".", ".."}
        and not part.endswith((" ", "."))
        and not re.search(r'[\\:\x00-\x1f"<>|*?]', part)
        and not re.fullmatch(r"(?i)(con|aux|prn|nul|com\d|lpt\d)(\..*)?", part)
        for part in parts
    )


def current_manifest(root):
    return json.loads((root / "manifest.json").read_bytes())


def installed(root, kit, expected):
    check(kit, True)
    manifest = kit / "manifest.json"
    if digest(manifest) != expected:
        raise ValueError("Unexpected kit")
    check(kit / "publisher.sig")
    target = verify_manifest(
        current_manifest(root),
        manifest.read_bytes(),
        (kit / "publisher.sig").read_bytes(),
        newer=False,
    )
    files = target["files"]
    actual = {}
    for path in kit.rglob("*"):
        if path.is_dir():
            check(path, True)
        elif path not in (manifest, kit / "publisher.sig"):
            actual[path.relative_to(kit).as_posix()] = digest(path)
    if actual != files:
        raise ValueError("Changed installation")
    return kit


def check_index(stream):
    # bundle.sign_update emits single-disk ZIPs without a comment or ZIP64.
    # Bound central directory allocation before ZipFile parses untrusted input.
    end = stream.seek(0, os.SEEK_END)
    if not 22 + 2 * 46 <= end <= LIMIT:
        raise ValueError("Invalid archive length")
    stream.seek(-22, os.SEEK_END)
    magic, disk, first, count, entries, length, offset, comment = struct.unpack(
        "<4s4H2LH", stream.read(22)
    )
    if (
        magic != b"PK\x05\x06"
        or disk
        or first
        or comment
        or count != entries
        or not 2 <= entries <= 40000
        or length > INDEX_LIMIT
        or offset + length != end - 22
    ):
        raise ValueError("Unexpected archive directory")
    stream.seek(-42, os.SEEK_END)
    if stream.read(4) == b"PK\x06\x07":
        raise ValueError("Unexpected ZIP64 locator")
    stream.seek(offset)
    for _ in range(entries):
        header = stream.read(46)
        if len(header) != 46 or header[:4] != b"PK\x01\x02":
            raise ValueError("Invalid archive directory")
        stream.seek(sum(struct.unpack_from("<3H", header, 28)), os.SEEK_CUR)
    if stream.tell() != end - 22:
        raise ValueError("Invalid archive entry count")
    stream.seek(0)


async def upload_io(func, *args):
    # Cancelling to_thread does not stop filesystem work. Keep the stream and
    # maintenance lock alive until the current write or verification has ended.
    worker = asyncio.create_task(asyncio.to_thread(func, *args))
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError:
        # A second cancellation (for example during shutdown) would cancel
        # a direct await even though the thread is still using the stream.
        while not worker.done():
            try:
                await asyncio.shield(worker)
            except asyncio.CancelledError:
                continue
        worker.result()
        raise


async def receive_package(request, home, root, target_id):
    """Bound both declared and actual bytes. Never keep the entire upload in RAM."""
    lengths = request.headers.getlist("content-length")
    if (
        len(lengths) != 1
        or not re.fullmatch("[1-9][0-9]{0,8}", lengths[0])
        or int(lengths[0]) > LIMIT
        or request.headers.getlist("transfer-encoding")
        or request.headers.getlist("content-encoding")
        or (target_id is not None and not re.fullmatch("[a-f0-9]{64}", target_id))
    ):
        raise ValueError("Invalid update request")
    length = int(lengths[0])
    check(home, True)
    if shutil.disk_usage(home).free < length + RESERVE:
        raise NoSpace
    try:
        with tempfile.TemporaryFile(dir=home, prefix=".scc-upload-") as stream:
            received = 0
            async with asyncio.timeout(180):
                async for part in request.stream():
                    received += len(part)
                    if received > length:
                        raise ValueError("Unexpected upload size")
                    if part and await upload_io(stream.write, part) != len(part):
                        raise NoSpace
            if received != length:
                raise ValueError("Incomplete upload")
            return await upload_io(package, home, root, stream, target_id)
    except OSError as error:
        if error.errno in {errno.ENOSPC, errno.EDQUOT}:
            raise NoSpace from None
        raise


def package(home, root, stream, target_id=None):
    """Check all bytes before creating a release, including on the second upload."""
    check_index(stream)
    local = current_manifest(root)
    with ZipFile(stream) as archive:
        entries = archive.infolist()
        names = {i.filename for i in entries}
        total = sum(i.file_size for i in entries)
        if (
            total > 2 * 1024**3
            or len(entries) > 40000
            or len({n.casefold() for n in names}) != len(entries)
            or archive.getinfo("manifest.json").file_size > 16 * 1024**2
            or archive.getinfo("publisher.sig").file_size != 64
            or any(
                i.orig_filename != i.filename
                or i.compress_type not in (ZIP_DEFLATED, ZIP_STORED)
                or i.flag_bits & 1
                or not safe(i.filename)
                or stat.S_IFMT(i.external_attr >> 16) not in (0, stat.S_IFREG)
                or i.external_attr & stat.FILE_ATTRIBUTE_REPARSE_POINT
                for i in entries
            )
        ):
            raise ValueError("Unexpected package")
        raw = archive.read("manifest.json")
        target = verify_manifest(local, raw, archive.read("publisher.sig"), newer=True)
        identifier = hashlib.sha256(raw).hexdigest()
        if names != {"manifest.json", "publisher.sig", *target["files"]}:
            raise ValueError("Unknown content")
        for name, sha in target["files"].items():
            with archive.open(name) as f:
                if hashlib.file_digest(f, "sha256").hexdigest() != sha:
                    raise ValueError("Corrupt payload")
        kit = home / ("release-" + identifier)
        required = 0 if present(kit) else total + len(names) * 4096
        # The cluster is live, so this estimate is only a preflight. A37 verifies
        # exact space again against a stopped, fully written checkpoint.
        required += 2 * sum(p.lstat().st_size for p in (home / "database").rglob("*"))
        if shutil.disk_usage(home).free < required + RESERVE:
            raise NoSpace
        if target_id is None:
            return dict(
                build=identifier,
                version=target["versions"]["syncthing-control-center"],
                sequence=target["updates"]["sequence"],
                platform=target["platform"],
                arch=target["arch"],
                postgres=target["versions"]["postgres"],
                current=digest(root / "manifest.json"),
                previous=local["updates"]["sequence"],
            )
        if identifier != target_id:
            raise ValueError("Package changed")
        if not present(kit):
            import secrets

            stage = home / (".release-" + secrets.token_hex(16))
            private_dir(stage)
            try:
                for entry in entries:
                    dest = stage / entry.filename
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    with archive.open(entry) as src, dest.open("xb") as out:
                        shutil.copyfileobj(src, out, length=1024**2)
                    if os.name != "nt":
                        dest.chmod(0o700 if entry.external_attr >> 16 & 0o111 else 0o600)
                installed(root, stage, identifier)
                stage.rename(kit)
            finally:
                if present(stage):
                    shutil.rmtree(stage)
        return installed(root, kit, identifier)


def read(home):
    path = home / "update.json"
    if not present(path):
        return {}
    check(path)
    record = json.loads(path.read_bytes())
    for key in ("active", "trial"):
        if record.get(key) and not re.fullmatch("[a-f0-9]{64}", record[key]):
            raise ValueError("Invalid pointer")
    return record


def save(home, record):
    from local_stack import write_private

    write_private(home / "update.json", json.dumps(record).encode())


def rollback(home, record):
    from local_stack import Cluster, write_private

    tx = Switch(home, write_private)
    if present(tx.path):
        tx.load()
        if tx.id != record["id"]:
            raise ValueError("Unrelated transaction")
        if tx.phase == "checking":
            tx.discard("http://127.0.0.1")
        else:
            if tx.phase == "testing" and present(home / "database/postmaster.pid"):
                database = Cluster(home)
                database.start("http://127.0.0.1")
                database.stop()
            tx.rollback()
    # A crash may have happened after the tentative migration updated state.json.
    from local_stack import ROOT

    service = Maintenance(home, ROOT / "manifest.json", write_private)
    service.save(prepared=False, build=record["previous"])
    save(home, dict(active=record["active"], result="rolled_back"))


def route(home, root, trial):
    """Resolve the installed program only under exclusive(home)."""
    record = read(home)
    if trial:
        if record.get("id") != trial or record.get("trial") != digest(root / "manifest.json"):
            raise ValueError("Expired trial")
        return None
    if record.get("trial"):
        rollback(home, record)
        record = read(home)
    if record.get("accepted") and present(home / "recovery.json"):
        from local_stack import write_private

        tx = Switch(home, write_private)
        tx.load()
        if tx.id == record["accepted"] and tx.phase == "testing":
            tx.path.unlink()
    active = record.get("active")
    if active and root != home / ("release-" + active):
        return installed(root, home / ("release-" + active), active)
    return None


def prepare(state, kit):
    tx = Switch(state.home, state.write)
    old = state.maintenance
    try:
        state.close()
        tx.create()
        record = dict(
            id=tx.id,
            active=read(state.home).get("active"),
            previous=old.build,
            trial=digest(kit / "manifest.json"),
        )
        save(state.home, record)
        service = Maintenance(state.home, kit / "manifest.json", state.write)
        service.before_start()
        item = service.state["copies"]["update"]
        inspect(service, "update", item["sha256"], tx.new)
        tx.apply()
        state.restart = (kit, tx.id)
    except Exception:
        state.operation = "update_error"
        state.stage, state.failure = "failed", "checkpoint"
        if not present(tx.path):
            save(state.home, dict(active=read(state.home).get("active"), result="rolled_back"))
        # Always go back through route(), including on insufficient disk space.
        state.restart = (None, None)


def finish(state, trial):
    confirm_ready(state)
    if trial:
        record = read(state.home)
        if record["id"] != trial or record["trial"] != state.maintenance.build:
            raise RuntimeError("Unexpected trial")
        save(state.home, dict(active=record["trial"], accepted=trial, result="updated"))
        (state.home / "recovery.json").unlink(missing_ok=True)
        state.operation = "updated"
    else:
        state.operation = read(state.home).get("result")


def supervise(kit, home, args, trial=None):
    cmd = [kit / PYTHON, "-I", "-B", "-S", kit / "launcher.py"]
    cmd.extend(["--entry", args.entry])
    if args.isolated_profile:
        cmd.extend(["--isolated-profile", home])
    if args.desktop:
        cmd.append("--desktop")
    if args.background and (args.desktop or not trial or args.isolated_profile):
        cmd.append("--background")
    if trial:
        cmd.extend(["--trial", trial])
    try:
        proc = subprocess.Popen(cmd, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except OSError:
        if not trial:
            raise
        return False
    if not trial:
        return True
    deadline = time.monotonic() + 180
    while proc.poll() is None and time.monotonic() < deadline:
        if not read(home).get("trial"):
            return True
        time.sleep(0.25)
    if proc.poll() is None:
        proc.terminate()
        proc.wait(timeout=15)
    return not read(home).get("trial")
