"""Signed offline kits. The original executable remains the stable entry point."""

import hashlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import time
from zipfile import ZipFile

from maintenance import Maintenance, check, digest, present
from recovery import RESERVE, NoSpace, Switch, confirm_ready, inspect, private_dir

LIMIT = 384 * 1024**2
PYTHON = "python/pythonw.exe" if os.name == "nt" else "python/bin/python3.12"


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


def package(home, root, data, target_id=None):
    """Check all bytes before creating any file, including on the second upload."""
    local = current_manifest(root)
    with ZipFile(io.BytesIO(data)) as archive:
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
