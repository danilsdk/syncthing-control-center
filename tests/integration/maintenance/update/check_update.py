"""Two real signed lab builds. Never pass a production signing key to this test."""

import hashlib
import json
import sys
import tempfile
import time
from pathlib import Path
from urllib.error import URLError
from zipfile import ZipFile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "recovery"))
from lab import Session, browser, external, launch, limited, seed, snapshot, temporary, wait_for  # noqa: E402


def variants(package, key, work):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    signing = Ed25519PrivateKey.from_private_bytes(key.read_bytes())
    wrong = Ed25519PrivateKey.generate()
    for name in ("broken", "untrusted"):
        with ZipFile(package) as src, ZipFile(work / (name + ".scc"), "x", 8) as dest:
            manifest = json.loads(src.read("manifest.json"))
            for entry in src.infolist():
                path = entry.filename
                if path in ("manifest.json", "publisher.sig"):
                    continue
                payload = src.read(entry)
                if name == "broken" and path == "launcher.py":
                    # Simulate a release defect after migrations, before service readiness.
                    payload = payload.replace(
                        b"self.db = migrate(settings)",
                        b"self.db = migrate(settings)\n        raise RuntimeError('test')",
                    )
                    manifest["files"][path] = hashlib.sha256(payload).hexdigest()
                dest.writestr(entry, payload)
            raw = json.dumps(manifest).encode()
            dest.writestr("manifest.json", raw)
            dest.writestr("publisher.sig", (wrong if name == "untrusted" else signing).sign(raw))


def wait_session(home, result, old):
    end = time.monotonic() + 180
    while time.monotonic() < end:
        try:
            client = Session(home / "session")
            if client.key != old and json.loads(client.call())["operation"] == result:
                assert client.stage("ready")
                return client
        except (URLError, ConnectionError, FileNotFoundError):
            pass
        time.sleep(0.15)
    raise RuntimeError("No verified restart")


def stop(client, home):
    client.change("stop")
    end = time.monotonic() + 45
    while (home / "session").exists() and time.monotonic() < end:
        time.sleep(0.15)
    assert not (home / "database/postmaster.pid").exists()


def check(old, package, key, work, bounded):
    home = work / "center"
    with external(old, home), tempfile.TemporaryDirectory() as tmp:
        files = Path(tmp)
        variants(package, key, files)
        owner, rows = seed(old, home, backup=False)
        selection = (home / "local-source.json").read_bytes()
        client, proc = launch(old, home)
        wait_for(lambda: client.stage("ready"), proc)

        def submit(action, file=package):
            start = time.monotonic()
            browser(HERE / "apply.cjs", home, dict(owner=owner, action=action, file=str(file)))
            return start

        submit("reject", files / "untrusted.scc")
        submit("cancel")
        if bounded:
            with limited(work):
                submit("space")
        assert not list(home.glob("release-*")) and not (home / "update.json").exists()
        for action in ("failed", "interrupt", "success"):
            started = submit(action, files / "broken.scc" if action == "failed" else package)
            if action == "interrupt":

                def in_switch():
                    path = home / "recovery.json"
                    return path.exists() and json.loads(path.read_bytes())["phase"] == "testing"

                wait_for(in_switch, proc)
                proc.kill()
                proc.wait(10)
                _, proc = launch(old, home)
            expected = "updated" if action == "success" else "rolled_back"
            client = wait_session(home, expected, client.key)
            print(action, "ready in", round(time.monotonic() - started, 2), "s", flush=True)
            assert snapshot(home) == rows
            assert selection == (home / "local-source.json").read_bytes()
            client.call("/api/auth/login", body=owner)
            build = json.loads(client.call("maintenance"))["build"]
            assert (build == hashlib.sha256((old / "manifest.json").read_bytes()).hexdigest()) == (
                action != "success"
            )
            assert not (home / "recovery.json").exists()
        stop(client, home)
        # Reopening the original launcher must dispatch to the accepted kit.
        import subprocess

        cmd = [
            old / ("python/pythonw.exe" if sys.platform == "win32" else "python/bin/python3.12"),
            "-I",
            "-B",
            "-S",
            old / "launcher.py",
            "--isolated-profile",
            home,
            "--background",
        ]
        subprocess.run(cmd, check=True, timeout=100)
        fresh = wait_session(home, "updated", client.key)
        assert snapshot(home) == rows
        stop(fresh, home)
        print("Signed update, two rollbacks, persistent restart and singleton verified")


if __name__ == "__main__":
    with temporary(sys.argv[4] if len(sys.argv) > 4 else None) as root:
        check(*(Path(arg).resolve() for arg in sys.argv[1:4]), root, len(sys.argv) > 4)
