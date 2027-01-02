"""Remove only a verified portable kit after its launcher has released the profile.

The short-lived receipt process imports only the standard library and maintenance.
No paths or deletion lists are accepted from the browser.
"""

import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from itertools import batched
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from maintenance import check, digest, present  # noqa: E402

WIN = os.name == "nt"
PYTHON = "python/python.exe" if WIN else "python/bin/python3.12"
BUTTON = "SCC.cmd" if WIN else "SCC.command"
FOLDERS = {"library", "postgres", "python", "syncthing", "tls", "ui"}
PENDING = "removal-pending.json"
RECEIPT = "removal-result.json"


def directory(path):
    if not path.is_absolute() or path == path.parent:
        raise ValueError("Invalid directory")
    for item in reversed([path, *path.parents]):
        check(item, True)
    if path.resolve(strict=True) != path:
        raise ValueError("Unexpected alias")


def installation_files(root, allowed):
    """Walk only private files, never through links or reparse points."""
    pending = [root]
    while pending:
        parent = pending.pop()
        directory(parent)
        for item in parent.iterdir():
            if stat.S_ISDIR(item.lstat().st_mode):
                check(item, True)
                if allowed is not None and item.relative_to(root).as_posix() not in allowed:
                    raise ValueError("Unexpected directory")
                if parent == root and item.name not in FOLDERS:
                    raise ValueError("Unrecognized directory")
                pending.append(item)
            else:
                yield item


def hashes(root, allowed=None):
    paths = installation_files(root, allowed)
    if not WIN:
        return {item.relative_to(root).as_posix(): digest(item) for item in paths}

    def read(item):
        check(item.parent, True)
        return item.relative_to(root).as_posix(), digest(item)

    # First reads of a freshly unpacked Windows kit can block for each file.
    # Limit both open handles and queued paths. Never parallelize deletion.
    result = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        for batch in batched(paths, 64):
            result.update(pool.map(read, batch))
    return result


def directories(files):
    for name in files:
        if (
            not name
            or ":" in name
            or "\\" in name
            or any(part in {"", ".", ".."} or part.endswith((" ", ".")) for part in name.split("/"))
        ):
            raise ValueError("Invalid relative name")
    return {p.as_posix() for name in files for p in Path(name).parents if p != Path(".")}


def verify(root, expected, *, release=False):
    directory(root)
    if digest(root / "manifest.json") != expected:
        raise ValueError("Build changed")
    files = json.loads((root / "manifest.json").read_bytes())["files"]
    inventory = hashes(root, directories(files))
    if not {PYTHON, BUTTON, "launcher.py", "maintenance.py", "ui/index.html"} <= files.keys():
        raise ValueError("Incomplete installation")
    for name in files:
        if "/" not in name and not (
            name
            in {
                BUTTON,
                "setup.html",
                "setup.css",
                "setup.js",
                "inter-latin.woff2",
                "inter-cyrillic.woff2",
            }
            or re.fullmatch("[a-z_]+[.]py", name)
        ):
            raise ValueError("Unrecognized file")
    known = files | {"manifest.json": expected}
    if release:
        known["publisher.sig"] = inventory["publisher.sig"]
    if inventory != known:
        raise ValueError("Foreign or changed files")
    return inventory


def startup(path, payload):
    if not present(path):
        return False
    directory(path.parent)
    check(path)
    if path.read_bytes() != payload:
        raise ValueError("Another login item")
    return True


def plan(state):
    import local_stack

    home = state.home
    directory(home)
    root, entry = local_stack.ROOT, getattr(local_stack, "ENTRY", local_stack.ROOT)
    if entry == home or home in entry.parents or entry in home.parents:
        raise ValueError("Profile overlaps installation")
    if any(
        present(home / name) for name in ("recovery.json", "incoming.sccmove", "outgoing.sccmove")
    ):
        raise ValueError("Other maintenance pending")
    builds = {}
    active = None
    if present(home / "update.json"):
        from update import installed, read

        active = read(home).get("active")
    if active:
        if root != home / ("release-" + active):
            raise ValueError("Unknown release")
        installed(entry, root, active)
        builds[str(root)] = verify(root, active, release=True)
    elif root != entry:
        raise ValueError("Unknown launcher")
    builds[str(entry)] = verify(entry, state.entry_build)
    if state.role == "center" and state.maintenance.build != digest(root / "manifest.json"):
        raise ValueError("Unexpected running build")
    item, payload = local_stack.autostart()
    if state.isolated:
        item = home / "lab-startup" / item.name
    enabled = startup(item, payload)
    return dict(
        builds=builds,
        home=str(home),
        entry=str(entry),
        item=str(item),
        payload=payload.hex(),
        enabled=enabled,
        role=state.role,
        active=active,
    )


def fingerprint(job):
    return hashlib.sha256(json.dumps(job, sort_keys=True).encode()).hexdigest()


def atomic(path, value):
    temp = path.with_name(".receipt-" + secrets.token_hex(12))
    with os.fdopen(os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as f:
        f.write(json.dumps(value).encode())
        f.flush()
        os.fsync(f.fileno())
    os.replace(temp, path)


def idle(root, files):
    if WIN:
        import ctypes
        from ctypes import wintypes

        # No sharing. Ask for write access on executables as a mapped image can
        # otherwise be opened for reading even though it cannot be removed.
        api = ctypes.WinDLL("kernel32", use_last_error=True)
        create = api.CreateFileW
        create.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.HANDLE,
        ]
        create.restype = wintypes.HANDLE
        api.CloseHandle.argtypes = [wintypes.HANDLE]
        for name in files:
            path = root / name
            if check(path).st_file_attributes & stat.FILE_ATTRIBUTE_READONLY:
                raise PermissionError
            access = 0x80010000
            if path.suffix.lower() in {".exe", ".dll", ".pyd"}:
                access |= 0x40000000
            handle = create(str(path), access, 0, None, 3, 0, None)
            if handle == wintypes.HANDLE(-1).value:
                raise PermissionError("Kit still in use")
            api.CloseHandle(handle)
    else:
        probe = subprocess.run(
            ["/usr/sbin/lsof", "-nP", "-t", "+D", root], capture_output=True, timeout=30
        )
        if probe.returncode != 1 or probe.stdout or probe.stderr:
            raise PermissionError("Cannot confirm idle kit")
        for path in {root.parent, *((root / name).parent for name in files)}:
            if not os.access(path, os.W_OK | os.X_OK):
                raise PermissionError


def erase(root, files, known=None):
    """No recursive removal, no wildcard paths, no descent through changed links."""
    directory(root)
    dirs = {root / name for name in directories(known or files)}
    if known is not None and not files.items() <= known.items():
        raise ValueError("Unknown content")
    for name, sha in files.items():
        path = root / name
        check(root, True)
        for part in path.relative_to(root).parents:
            check(root / part, True)
        if digest(path) != sha:
            raise ValueError("File changed")
        path.unlink()
    for path in sorted(dirs, key=lambda p: len(p.parts), reverse=True):
        if present(path):
            directory(path)
            path.rmdir()
    root.rmdir()


@contextmanager
def locked(home):
    # Same nonblocking lock as local_stack.exclusive. The helper has no application imports.
    with (home / "instance.lock").open("r+b") as lock:
        if WIN:
            import msvcrt

            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def close_session(path, url):
    # Only the launcher closes the handoff. The separate removal helper
    # runs from a minimal copy without the launcher's session module.
    from session_file import retryable_denial

    # A launcher opening the current session on Windows briefly denies deletion.
    # Do not let a transient reader break the handoff to an update or a removal.
    deadline = time.monotonic() + 4
    while True:
        try:
            check(path)
            if path.read_bytes() != url.encode("ascii"):
                raise ValueError("Session changed")
            path.unlink()
            return
        except FileNotFoundError:
            return
        except PermissionError as exc:
            if not retryable_denial(exc) or time.monotonic() >= deadline:
                raise
            time.sleep(0.05)


def verify_stopped(home):
    if present(home / "session") or present(home / "database/postmaster.pid"):
        raise ValueError("Stop unconfirmed")


def desktop_result(home, transaction, profile, generation):
    """Translate only this generation's private receipt to an A41 message."""
    for field in (transaction, profile, generation):
        if not re.fullmatch("[a-f0-9]{32}", field):
            raise ValueError("Invalid removal context")
    message = dict(v=1, id=transaction, action="removal", status="unknown")
    receipt = home / RECEIPT
    expected = dict(v=1, id=transaction, profile=profile, generation=generation, status="retained")
    try:
        directory(home)
        if present(home / PENDING) or check(receipt).st_size > 512:
            return message
        if (
            check(home / "desktop.id").st_size != 32
            or (home / "desktop.id").read_bytes() != profile.encode()
        ):
            return message
        pairs = json.loads(receipt.read_bytes(), object_pairs_hook=list)
        if (
            isinstance(pairs, list)
            and len(pairs) == len(expected)
            and all(type(pair) is tuple for pair in pairs)
        ):
            record = dict(pairs)
            if record == expected and type(record["v"]) is int:
                message["status"] = "retained"
    except (OSError, ValueError):
        pass
    return message


def execute(job):
    home = Path(job["home"])
    item, payload = Path(job["item"]), bytes.fromhex(job["payload"])
    directory(home)
    with locked(home):
        check(home / PENDING)
        pending_record = json.loads((home / PENDING).read_bytes())
        if (
            pending_record.get("id") != job["id"]
            or not re.fullmatch("[a-f0-9]{32}", job["id"])
            or pending_record.get("plan") != fingerprint(job)
        ):
            raise ValueError("Stale confirmation")
        verify_stopped(home)
        if pending_record["desktop"]:
            if present(home / "desktop.json"):
                raise ValueError("Desktop still active")
            check(home / "desktop.id")
            if (home / "desktop.id").read_bytes() != job["profile"].encode("ascii"):
                raise ValueError("Desktop profile changed")
        if (home / "role").read_text("ascii") != job["role"]:
            raise ValueError("Role changed")
        if startup(item, payload) != job["enabled"]:
            raise ValueError("Login item changed")
        moves = []
        for source, files in job["builds"].items():
            root = Path(source)
            if hashes(root, directories(files)) != files:
                raise ValueError("Changed installation")
            idle(root, files)
            target = root.with_name(".scc-removing-" + job["id"])
            if present(target):
                raise FileExistsError
            moves.append((root, target, files))
        pending = home / PENDING
        record = dict(id=job["id"], role=job["role"], roots=list(job["builds"]))
        moved = []
        active_record = None
        try:
            if job["active"]:
                # If interrupted between renames, the stable launcher must
                # never dispatch to an already removed update directory.
                update = home / "update.json"
                check(update)
                record_before = json.loads(update.read_bytes())
                if record_before.get("active") != job["active"]:
                    raise ValueError("Changed release")
                atomic(update, {})
                active_record = record_before
            for root, target, files in moves:
                root.rename(target)
                moved.append((root, target))
                if hashes(target, directories(files)) != files:
                    raise ValueError("Changed during rename")
            if startup(item, payload) != job["enabled"]:
                raise ValueError("Login item changed")
            if job["enabled"]:
                item.unlink()
        except BaseException:
            for original, stage in reversed(moved):
                if not present(original):
                    stage.rename(original)
            if active_record is not None and present(home / ("release-" + job["active"])):
                atomic(update, active_record)
            raise
        for root, target, files in moves:
            erase(target, files)
            if present(root) or present(target):
                raise RuntimeError("Removal incomplete")
        verify_stopped(home)
        if present(item):
            raise ValueError("Login item still present")
        if pending_record["desktop"]:
            record = dict(
                v=1,
                id=job["id"],
                profile=job["profile"],
                generation=job["generation"],
                status="retained",
            )
        else:
            record["status"] = "removed"
        atomic(home / RECEIPT, record)
        pending.unlink()


def cache_paths(home):
    return home / ".removal-runtime", home / ".removal-runtime.json"


def clean_cache(home):
    root, ledger = cache_paths(home)
    if not present(ledger):
        return
    check(ledger)
    files = json.loads(ledger.read_bytes())
    if not isinstance(files, dict) or any(
        name not in {"maintenance.py", "removal.py"} and not name.startswith("python/")
        for name in files
    ):
        raise ValueError("Unknown cache")
    if present(root):
        actual = hashes(root, directories(files))
        if not actual.items() <= files.items():
            raise ValueError("Changed temporary runtime")
        idle(root, actual)
        erase(root, actual, files)
    ledger.unlink()


def helper(home, root, files, transaction, desktop):
    from local_stack import HIDDEN

    clean_cache(home)
    dest, ledger = cache_paths(home)
    selected = {}
    for name, sha in files.items():
        if name not in {"removal.py", "maintenance.py"} and not name.startswith("python/"):
            continue
        if WIN and name.startswith(("python/tcl/", "python/include/", "python/libs/")):
            continue
        selected[name] = sha
    if present(dest):
        raise FileExistsError
    atomic(ledger, selected)
    dest.mkdir(mode=0o700)
    for name in selected:
        path = dest / name
        path.parent.mkdir(parents=True, exist_ok=True)
        # A kill during copy cannot leave a partial executable in the helper.
        temp = home / (".runtime-part-" + secrets.token_hex(12))
        with (root / name).open("rb") as src, temp.open("xb") as out:
            shutil.copyfileobj(src, out)
        temp.chmod(0o700)
        temp.rename(path)
    if hashes(dest) != selected:
        raise ValueError("Unverified runtime")
    port_file = home / ".removal-ready"
    if present(port_file):
        check(port_file)
        port_file.unlink()
    proc = subprocess.Popen(
        [dest / PYTHON, "-I", "-B", "-S", dest / "removal.py"],
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=HIDDEN,
        cwd=home,
    )
    try:
        until = time.monotonic() + 20
        while time.monotonic() < until and proc.poll() is None:
            if present(port_file):
                check(port_file)
                reply = json.loads(port_file.read_bytes())
                port_file.unlink()
                validate_reply(reply, transaction, desktop)
                return proc, reply
            time.sleep(0.1)
        raise RuntimeError("Receipt unavailable")
    except BaseException:
        proc.stdin.close()
        raise


def previous_cleanup(job):
    pending = Path(job["home"]) / PENDING
    if not present(pending):
        return
    check(pending)
    previous = json.loads(pending.read_bytes())
    if not re.fullmatch("[a-f0-9]{32}", previous["id"]) or previous["role"] != job["role"]:
        raise ValueError("Unknown attempt")
    for name in previous["roots"]:
        if name not in job["builds"]:
            continue
        original = Path(name)
        stage = original.with_name(".scc-removing-" + previous["id"])
        if not present(stage):
            continue
        # Only a fresh confirmation for the same installation and manifest
        # may finish an interrupted deletion. Never follow paths from a journal.
        expected = job["builds"][name]
        if expected["manifest.json"] != previous["manifests"][name]:
            raise ValueError("Different kit")
        actual = hashes(stage, directories(expected))
        if not actual.items() <= expected.items():
            raise ValueError("Contents changed")
        idle(stage, actual)
        erase(stage, actual, expected)


def validate_reply(reply, transaction, desktop):
    expected = {"v": 1, "id": transaction}
    if not desktop:
        port = reply.get("port")
        if type(port) is not int or not 1024 <= port < 65536:
            raise ValueError("Invalid receipt port")
        expected["port"] = port
    if reply != expected or type(reply["v"]) is not int:
        raise ValueError("Unexpected helper")


def begin(state, job):
    from local_stack import ROOT

    home = state.home
    previous_cleanup(job)
    job["id"] = secrets.token_hex(16)
    desktop = getattr(state, "desktop", None) is not None
    if desktop:
        context = state.desktop.record
        if type(context["v"]) is not int or context["v"] != 1:
            raise ValueError("Incompatible window")
        for field in ("profile", "generation"):
            if not re.fullmatch("[a-f0-9]{32}", context[field]):
                raise ValueError("Invalid window")
            job[field] = context[field]
    atomic(
        home / PENDING,
        dict(
            id=job["id"],
            plan=fingerprint(job),
            desktop=desktop,
            origin=state.origin,
            role=job["role"],
            roots=list(job["builds"]),
            manifests={k: v["manifest.json"] for k, v in job["builds"].items()},
        ),
    )
    process, reply = helper(home, ROOT, job["builds"][str(ROOT)], job["id"], desktop)
    state.removal = process, job
    if desktop:
        return reply | dict(action="removal", status="unknown")
    return reply


def handoff(state):
    process, job = state.removal
    with process.stdin as pipe:
        if state.worker or state.agent or state.cluster.owned or state.device or state.hub:
            raise ValueError("Shutdown failed")
        pipe.write(json.dumps(job).encode())


def wait_parent(pid):
    if WIN:
        import ctypes
        from ctypes import wintypes

        api = ctypes.WinDLL("kernel32", use_last_error=True)
        api.OpenProcess.restype = wintypes.HANDLE
        handle = api.OpenProcess(0x100000, False, pid)
        if not handle:
            if ctypes.get_last_error() == 87:  # already gone
                return
            raise PermissionError
        try:
            if api.WaitForSingleObject(wintypes.HANDLE(handle), 30000) != 0:
                raise TimeoutError
        finally:
            api.CloseHandle(wintypes.HANDLE(handle))
    else:
        deadline = time.monotonic() + 30
        while os.getppid() == pid:
            if time.monotonic() >= deadline:
                raise TimeoutError
            time.sleep(0.1)


def receipt():
    import threading

    home = Path.cwd()
    parent = os.getppid()
    check(home / PENDING)
    pending = json.loads((home / PENDING).read_bytes())
    origin = pending["origin"]
    if not re.fullmatch(r"http://127\.0\.0\.1:[0-9]{4,5}", origin):
        raise ValueError("Invalid setup origin")
    if not re.fullmatch("[a-f0-9]{32}", pending["id"]):
        raise ValueError("Invalid transaction")
    reply = {"v": 1, "id": pending["id"]}

    def run():
        job = json.load(sys.stdin.buffer)
        if Path(job["home"]) != home or fingerprint(job) != pending["plan"]:
            raise ValueError("Unknown maintenance plan")
        wait_parent(parent)
        execute(job)

    if pending["desktop"]:
        # A native host reads only the matching local receipt after shutdown.
        # Do not expose a second origin or navigate a WebView to another listener.
        atomic(home / ".removal-ready", reply)
        run()
        return

    done = threading.Event()
    outcome = "waiting"

    class Result(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if (
                self.path != "/result"
                or self.headers.get_all("host") != [f"127.0.0.1:{server.server_port}"]
                or self.headers.get_all("origin") != [origin]
                or "cookie" in self.headers
            ):
                self.send_error(404)
                return
            status = outcome
            body = json.dumps(reply | {"status": status}).encode()
            self.send_response(200)
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header(
                "Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'"
            )
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)
            if status != "waiting":
                done.set()

    class Server(HTTPServer):
        allow_reuse_address = False

        def get_request(self):
            conn, peer = super().get_request()
            conn.settimeout(4)
            return conn, peer

    with Server(("127.0.0.1", 0), Result) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        atomic(home / ".removal-ready", reply | {"port": server.server_port})
        try:
            run()
        except Exception:
            outcome = "failed"
        else:
            outcome = "removed"
        done.wait(90)
        server.shutdown()
        thread.join()


if __name__ == "__main__":
    receipt()
