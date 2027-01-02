"""Policy checks with disposable files. Apple command invocations are recorded only."""

import importlib.util
import json
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[5] / "deploy/macos/distribution/image.py"
SPEC = importlib.util.spec_from_file_location("dmg_builder", SCRIPT)
image = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(image)
native = image.signing_tools()


@pytest.fixture
def payload(tmp_path):
    root = tmp_path / "SCC.app" / native.PORTABLE
    for name in native.REQUIRED:
        file = root / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(bytes.fromhex("cffaedfe") if name in native.NATIVE else b"test")
        file.chmod(0o700)
    doc = {
        "platform": "Darwin",
        "arch": "arm64",
        "versions": {"syncthing": "test"},
        "files": native.hashes(root),
    }
    (root / "manifest.json").write_text(json.dumps(doc))
    return root


@pytest.mark.parametrize("problem", ["extra", "modified", "missing", "incomplete", "permission"])
def test_verify_every_component(payload, monkeypatch, problem):
    doc = native.verify_payload(payload)
    index = payload / "ui/index.html"
    if problem == "extra":
        (payload / "foreign").write_bytes(b"test")
    if problem == "modified":
        index.write_text("changed")
    if problem == "missing":
        index.unlink()
    if problem == "incomplete":
        index.unlink()
        del doc["files"]["ui/index.html"]
        (payload / "manifest.json").write_text(json.dumps(doc))
    if problem == "permission":
        monkeypatch.setattr(native.os, "access", lambda *args: False)
    with pytest.raises(ValueError):
        native.verify_payload(payload)


@pytest.mark.parametrize("kind", ["relative", "outside", "absolute", "manifest", "broken"])
def test_symlinks(payload, tmp_path, kind):
    external = tmp_path / "example"
    external.write_bytes(b"test")
    link = payload / "alias"
    target = Path("launcher.py")
    if kind == "outside":
        target = external.relative_to(payload, walk_up=True)
    elif kind == "broken":
        target = Path("missing")
    elif kind == "absolute":
        target = payload / "launcher.py"
    elif kind == "manifest":
        link = payload / "manifest.json"
        link.rename(payload / "index")
        target = Path("index")
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("Symlink creation unavailable")
    if kind == "relative":
        files = native.hashes(payload)
        assert files["alias"] == files["launcher.py"]
    else:
        with pytest.raises(ValueError, match="link"):
            native.hashes(payload)


def test_native_inventory_and_apple_commands(payload, tmp_path, monkeypatch):
    commands = []

    def record(*args, capture=False):
        commands.append(args)
        if capture:
            assert args[:2] == ("/usr/bin/file", "-b")
            return "Java class" if args[-1].suffix == ".class" else "Mach-O 64-bit executable arm64"

    monkeypatch.setattr(native, "run", record)
    (payload / "test.class").write_bytes(bytes.fromhex("cafebabe"))
    code = {payload / name for name in native.NATIVE}
    assert set(native.native_files(payload)) == code
    (payload / "test.class").unlink()
    app = tmp_path / "SCC.app"
    native.verify_app(app)
    expected = code | {app / "Contents/MacOS/SCC"}
    assert {args[1] for args in commands if args[0] == "/usr/bin/lipo"} == expected
    assert commands[-1] == ("/usr/bin/codesign", "--verify", "--deep", "--strict", app)
    assert set(commands[-2][4:]) == expected


def test_notary_requires_acceptance_before_stapling(monkeypatch, tmp_path):
    actions = []

    def reject(*args, **kwargs):
        actions.append(args[1:3])
        return '{"status":"Invalid"}'

    monkeypatch.setattr(native, "run", reject)
    monkeypatch.setenv("CI", "true")
    with pytest.raises(ValueError):
        native.notarize(tmp_path, tmp_path, "lab")
    assert not actions
    monkeypatch.delenv("CI")
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    with pytest.raises(ValueError):
        native.notarize(tmp_path, tmp_path, "lab")
    assert actions == [("notarytool", "submit")]
