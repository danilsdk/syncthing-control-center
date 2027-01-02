"""Cross-platform checks for the image policy. No Apple tools or credentials."""

import hashlib
import importlib.util
import json
import plistlib
from pathlib import Path
from types import SimpleNamespace

import pytest

HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("check_image", HERE / "check_image.py")
check = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(check)
image = check.image
DEVELOPER = "Developer ID Application: Example (AB12345678)"


def manifest():
    return {
        "platform": "Darwin",
        "arch": "arm64",
        "compatibility": image.COMPATIBILITY,
        "updates": {"publisher": "a" * 64, "sequence": 3},
    }


@pytest.mark.parametrize("build", [True, -3, 0, "3", 10000])
def test_bad_version(build):
    with pytest.raises(ValueError):
        image.settings(manifest(), build, "-", None)


@pytest.mark.parametrize(
    "identity,profile",
    [("-", "keychain"), (DEVELOPER, None), ("Mac Developer", "lab"), (DEVELOPER, "--help")],
)
def test_invalid_signing_mode(identity, profile, monkeypatch):
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    with pytest.raises(ValueError):
        image.settings(manifest(), 3, identity, profile)


@pytest.mark.parametrize(
    "key,value",
    [
        ("platform", "Windows"),
        ("arch", "x86_64"),
        ("compatibility", {"host": 2}),
        ("updates", {"publisher": "a" * 64, "sequence": 2}),
        ("updates", {"publisher": "untrusted", "sequence": 3}),
    ],
)
def test_wrong_release_input(key, value, monkeypatch):
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    with pytest.raises(ValueError):
        image.settings({**manifest(), key: value}, 3, DEVELOPER, "lab")


@pytest.mark.parametrize("field", ["host", "protocol", "profile"])
@pytest.mark.parametrize("version", [True, 1.0])
@pytest.mark.parametrize("identity,profile", [("-", None), (DEVELOPER, "lab")])
def test_contract_requires_integer_versions(field, version, identity, profile, monkeypatch):
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    candidate = manifest()
    candidate["compatibility"] = {**candidate["compatibility"], field: version}
    with pytest.raises(ValueError, match="Incompatible desktop kit"):
        image.settings(candidate, 3, identity, profile)


def test_no_release_in_ci_or_from_legacy_kit(monkeypatch):
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    candidate = manifest()
    assert image.settings(candidate, 3, DEVELOPER, "lab")
    monkeypatch.setenv("CI", "true")
    with pytest.raises(ValueError):
        image.settings(candidate, 3, DEVELOPER, "lab")
    monkeypatch.delenv("CI")
    del candidate["compatibility"]
    assert not image.settings(candidate, 1, "-", None)
    with pytest.raises(ValueError):
        image.settings(candidate, 3, DEVELOPER, "lab")


def test_no_mount_outside_disposable_apple_runner(monkeypatch, tmp_path):
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    with pytest.raises(ValueError, match="disposable"):
        check.check(tmp_path, "0" * 64, tmp_path, tmp_path)


def bundle(tmp_path):
    app = tmp_path / "SCC.app"
    (app / "Contents").mkdir(parents=True)
    (app / "Contents/Info.plist").write_bytes(
        plistlib.dumps(
            {
                "CFBundleIdentifier": image.IDENTIFIER,
                "CFBundleExecutable": "SCC",
                "CFBundlePackageType": "APPL",
                "CFBundleVersion": "3",
                "LSMinimumSystemVersion": "13.0",
            }
        )
    )
    return app


@pytest.mark.parametrize(
    "key,value",
    [
        ("CFBundleIdentifier", "lab"),
        ("LSUIElement", True),
        ("CFBundleVersion", "1"),
        ("CFBundleExecutable", "Launcher"),
    ],
)
def test_not_the_expected_foreground_window(tmp_path, key, value):
    app = bundle(tmp_path)
    p = app / "Contents/Info.plist"
    p.write_bytes(plistlib.dumps({**plistlib.loads(p.read_bytes()), key: value}))
    with pytest.raises(ValueError):
        image.verify_window(app, 3)


@pytest.mark.parametrize("corrupt", [True, False])
def test_signing_refreshes_only_code_before_outer_signature(tmp_path, corrupt):
    app = bundle(tmp_path)
    root = app / "Contents/Resources/Portable"
    root.mkdir(parents=True)
    binary, panel, index = root / "SCC", root / "panel", root / "manifest.json"
    binary.write_bytes(b"native")
    panel.write_bytes(b"original")
    signed = []

    def digest(p):
        return hashlib.sha256(p.read_bytes()).hexdigest()

    def hashes(path):
        return {p.name: digest(p) for p in path.iterdir() if p != index}

    def sign(path, identity, *, executable):
        assert identity == "-" and executable
        if path == binary:
            binary.write_bytes(b"signed")
            if corrupt:
                panel.write_bytes(b"changed")
        else:
            assert path == app
            assert json.loads(index.read_bytes())["files"] == hashes(root)
        signed.append(path)

    original = {**manifest(), "files": hashes(root)}
    index.write_text(json.dumps(original))
    tools = SimpleNamespace(
        PORTABLE=root.relative_to(app),
        NATIVE=("SCC",),
        digest=digest,
        hashes=hashes,
        sign=sign,
        run=lambda *args: None,
        verify_app=lambda path: None,
        native_files=lambda directory: [binary],
        verify_payload=lambda path: json.loads(index.read_bytes()),
    )
    if corrupt:
        with pytest.raises(ValueError, match="Unexpected change"):
            image.seal(tools, app, original, 3, "-")
        assert signed == [binary]
    else:
        image.seal(tools, app, original, 3, "-")
        assert signed == [binary, app]
        assert original["files"]["SCC"] != digest(binary)


def test_launch_requires_disposable_host(monkeypatch, tmp_path):
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    with pytest.raises(ValueError, match="disposable"):
        check.launch(tmp_path)
    with pytest.raises(ValueError, match="private"):
        check.replacement(tmp_path, None, None)


@pytest.mark.parametrize("case", ["ok", "missing", "backup", "refused", "uncertain"])
def test_staged_copy_and_rollback(tmp_path, case):
    app, incoming, backup = (tmp_path / name for name in ("SCC.app", "Next.app", "previous"))
    app.mkdir()
    (app / "build").write_bytes(b"old")
    if case != "missing":
        incoming.mkdir()
        (incoming / "build").write_bytes(b"new")
    if case == "backup":
        backup.mkdir()
        (backup / "build").write_bytes(b"keep")
    opened = []

    def start():
        opened.append((app / "build").read_bytes())
        if case == "refused":
            raise check.LaunchDenied
        if case == "uncertain":
            raise TimeoutError

    if case == "ok":
        check.switch_copies(app, incoming, backup, start)
    else:
        failure = {
            "backup": ValueError,
            "missing": FileNotFoundError,
            "refused": check.LaunchDenied,
            "uncertain": TimeoutError,
        }[case]
        with pytest.raises(failure):
            check.switch_copies(app, incoming, backup, start)
    assert opened == ([] if case in ("missing", "backup") else [b"new"])
    if case in ("ok", "uncertain"):
        assert (app / "build").read_bytes() == b"new"
        assert (backup / "build").read_bytes() == b"old"
        assert not incoming.exists()
    else:
        assert (app / "build").read_bytes() == b"old"
        if case != "missing":
            assert (incoming / "build").read_bytes() == b"new"
        if case == "backup":
            assert (backup / "build").read_bytes() == b"keep"
        else:
            assert not backup.exists()


def test_denial_must_be_an_os_error():
    with pytest.raises(ValueError, match="permission"):
        check.expect_denial(lambda: None)

    def missing():
        raise FileNotFoundError

    with pytest.raises(FileNotFoundError):
        check.expect_denial(missing)


@pytest.mark.parametrize("case", ["other", "existing", "root", "wrong-name", "wrong-os", "ok"])
def test_source_check_only_uses_new_home(case, tmp_path, monkeypatch):
    sources = image.load(HERE / "check_sources.py")
    home = tmp_path / ("personal" if case == "wrong-name" else "scc-sources-test")
    home.mkdir()
    monkeypatch.chdir(home)
    for key in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(key, str(tmp_path if case == "other" else home))
    sources.sys = SimpleNamespace(platform="linux" if case == "wrong-os" else "darwin")
    sources.os = SimpleNamespace(getuid=lambda: 0 if case == "root" else 501)
    if case == "existing":
        (home / "keep").touch()
    if case == "ok":
        support = home / "Library/Application Support"
        assert sources.new_home() == (
            support / "SCC Local",
            support / "Syncthing",
            home / ".config/syncthing",
        )
    else:
        with pytest.raises(ValueError, match="disposable"):
            sources.new_home()
        assert not (home / "Library").exists()
        assert (home / "keep").exists() == (case == "existing")


def test_temporary_refusal_restores_original_permissions():
    sources = image.load(HERE / "check_sources.py")
    modes = []
    file = SimpleNamespace(stat=lambda: SimpleNamespace(st_mode=0o100640), chmod=modes.append)
    sources.os = SimpleNamespace(access=lambda *_: False, R_OK=4)
    with pytest.raises(RuntimeError, match="interrupted"):
        with sources.deny_read(file):
            raise RuntimeError("interrupted")
    assert modes == [0, 0o640]


def test_external_version_checks_the_archive_before_extraction(tmp_path):
    sources = image.load(HERE / "check_sources.py")
    archive = tmp_path / sources.ARCHIVE
    archive.write_bytes(b"unexpected archive")
    binary = tmp_path / "previous"
    with pytest.raises(ValueError, match="external"):
        sources.previous_binary(archive, binary)
    assert not binary.exists()


@pytest.mark.parametrize("existing", ["Syncthing", "SCC Local"])
def test_conflicting_account_is_untouched(tmp_path, existing):
    parent = tmp_path / "Library/Application Support"
    parent.mkdir(parents=True)
    assert check.clean_profile(tmp_path) == parent / "SCC Local"
    conflict = parent / existing
    conflict.mkdir()
    with pytest.raises(ValueError, match="fresh"):
        check.clean_profile(tmp_path)
    assert list(parent.iterdir()) == [conflict]


@pytest.mark.parametrize(
    "event", [b"", b"WINDOW 0 1\n", b"WINDOW 4 2\nWINDOW 4 3\n", b"WINDOW 4 2 extra\n"]
)
def test_ambiguous_window(event):
    with pytest.raises(ValueError, match="visible window"):
        check.window_event(event)


@pytest.mark.parametrize("case", ["pid", "window", "generation", "stage", "quit", "identity", "ok"])
def test_launch_protocol(case, monkeypatch, tmp_path):
    monkeypatch.setattr(check.time, "sleep", lambda delay: None)
    descriptor = tmp_path / "desktop.json"
    descriptor.write_text("test")
    (tmp_path / "desktop.id").write_text("other" if case == "identity" else "test")
    calls = []

    def probe(action, pid):
        calls.append((action, pid))
        if action == "quit":
            return b"" if case == "quit" else b"STOPPED\n"
        if pid:
            if case == "pid":
                return b"WINDOW 2 70\n"
            if case == "window":
                return b"WINDOW 1 71\n"
        return b"WINDOW 1 70\n"

    def record(path):
        assert path == tmp_path
        return {"profile": "test", "generation": len(calls) if case == "generation" else 1}

    def change(action):
        assert action == "stop"
        calls.append(("stop", 1))
        descriptor.unlink()

    client = SimpleNamespace(
        state=lambda: {"stage": "ready" if case == "stage" else "choose"},
        change=change,
    )
    runtime = SimpleNamespace(
        descriptor=record,
        Native=lambda data: SimpleNamespace(connect=lambda: client),
        wait_for=lambda read, timeout: read(),
    )
    if case == "ok":
        check.exercise(probe, runtime, tmp_path)
        assert calls == [("open", 0), ("open", 1), ("stop", 1), ("quit", 1)]
    else:
        with pytest.raises(ValueError):
            check.exercise(probe, runtime, tmp_path)
        if case in {"pid", "window", "generation", "stage"}:
            assert calls == [("open", 0), ("open", 1)]
            assert descriptor.is_file()
