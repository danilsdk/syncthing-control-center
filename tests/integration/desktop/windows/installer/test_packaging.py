"""Checks for the disposable Windows preview builder, including non-Windows CI."""

import importlib.util
import json
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[5] / "scripts/build_windows_installer.py"
spec = importlib.util.spec_from_file_location("windows_builder", SCRIPT)
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)


@pytest.mark.parametrize(
    "part",
    [
        "",
        "/x",
        "./x",
        "x//file",
        "x/.",
        "x/..",
        "../outside",
        "x:y",
        "c:/test",
        "x\\y",
        "x/",
        "AUX.ini",
        "aux",
        "test/LPT2",
        "Com1",
        "nul.bin",
        "core/.. ",
        "tail.",
        "x/ file",
        "tab\t",
        "𝔸",
        "q?",
        "a" * 181,
    ],
)
def test_bad_names(part):
    with pytest.raises(ValueError):
        builder.validate_name(part)


def test_refuse_runtime_before_powershell(tmp_path):
    runtime = tmp_path / builder.RUNTIME
    runtime.write_bytes(b"unknown runtime")
    with pytest.raises(ValueError, match="Unexpected Microsoft"):
        builder.prepare_runtime(runtime, tmp_path / "unknown", tmp_path / "icon")


@pytest.mark.parametrize("bad", [True, None, "A" * 64, "a" * 63, 'a";', "a" * 64 + "\n"])
def test_refuse_invalid_embedded_publisher(bad):
    with pytest.raises(ValueError, match="publisher"):
        builder.core_identity({"updates": {"publisher": bad}})


def test_embedded_identity():
    manifest = {"versions": {"postgres": "postgres (PostgreSQL) 17.11"}}
    assert builder.core_identity(manifest) == ("", "17")
    manifest["updates"] = {"publisher": "a" * 64}
    assert builder.core_identity(manifest) == ("a" * 64, "17")
    manifest["versions"]["postgres"] = '17";'
    with pytest.raises(ValueError, match="PostgreSQL"):
        builder.core_identity(manifest)


def test_deterministic_inventory(tmp_path):
    a = tmp_path / "alpha"
    b = tmp_path / "beta"
    a.write_bytes(b"A")
    b.write_bytes(b"B")
    index = tmp_path / "expected"
    builder.index(index, {"file 2": b, "dir/file 1": a})
    assert (
        index.read_bytes()
        == f"{builder.digest(a)} dir/file 1\n{builder.digest(b)} file 2\n".encode()
    )
    with pytest.raises(FileExistsError):
        builder.index(index, {})


@pytest.mark.parametrize(
    "error",
    [
        "duplicate",
        "changed",
        "outside",
        "wrong-system",
        "missing",
        "protocol",
        "boolean-host",
        "boolean-protocol",
        "boolean-profile",
        "float-protocol",
        "lab",
        "missing-urllib",
        "missing-email/mime",
        "missing-pydoc_data",
        "complete",
    ],
)
def test_verify_before_packaging(tmp_path, error, monkeypatch):
    core = tmp_path / "Core"
    core.mkdir()
    required = (
        "launcher.py",
        "library/desktop/channel.py",
        "ui/index.html",
        "python/pythonw.exe",
        "python/Lib/urllib/__init__.py",
        "python/Lib/email/mime/__init__.py",
        "python/Lib/pydoc_data/__init__.py",
        "postgres/bin/postgres.exe",
        "syncthing/syncthing.exe",
    )
    files = {}
    for name in required:
        path = core / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"" if name.endswith("/__init__.py") else b"demo")
        files[name] = builder.digest(path)
    metadata = {
        "platform": "Windows",
        "arch": "AMD64",
        "compatibility": {"kind": "core", "host": 1, "protocol": 1, "profile": 1},
        "files": files,
        "versions": {},
    }
    for name in builder.APP:
        (tmp_path / name).write_bytes("SCC Preview A45".encode("utf-16le"))
    monkeypatch.setattr(builder, "LIBRARIES", {})
    if error == "duplicate":
        files["LAUNCHER.py"] = files["launcher.py"]
    elif error == "outside":
        files["../outside"] = "invalid"
    elif error == "changed":
        (core / "launcher.py").write_text("different")
    elif error == "wrong-system":
        metadata["platform"] = "Darwin"
    elif error == "missing":
        del files["ui/index.html"]
    elif error == "protocol":
        metadata["compatibility"]["host"] = 4
    elif error.startswith("boolean-"):
        metadata["compatibility"][error.removeprefix("boolean-")] = True
    elif error == "float-protocol":
        metadata["compatibility"]["protocol"] = 1.0
    elif error == "lab":
        (tmp_path / "SCC.exe").write_bytes(b"ProbeExchange" + "SCC Preview A45".encode("utf-16le"))
    elif error.startswith("missing-"):
        # Simulate the runtime distribution dropping even its empty package files
        # before the manifest is created. All remaining hashes are still correct.
        marker = f"python/Lib/{error.removeprefix('missing-')}/__init__.py"
        (core / marker).unlink()
        del files[marker]
    (core / "manifest.json").write_text(json.dumps(metadata))
    if error == "complete":
        paths, _ = builder.sources(core, tmp_path)
        assert "Core/python/Lib/urllib/__init__.py" in paths
        return
    with pytest.raises(
        ValueError, match="Incomplete core" if error.startswith("missing") else None
    ):
        builder.sources(core, tmp_path)


def test_paths_listed_in_inventory_must_not_be_symlinks(tmp_path):
    file = tmp_path / "a"
    file.write_bytes(b"a")
    link = tmp_path / "b"
    try:
        link.symlink_to(file)
    except OSError:
        pytest.skip("Symlink creation unavailable")
    with pytest.raises(ValueError):
        builder.plain(link)


def test_empty_windows_stage_with_short_name(tmp_path):
    import ctypes
    import sys

    if sys.platform != "win32":
        pytest.skip("Windows short path")
    directory = tmp_path / "long name for installer test"
    directory.mkdir()
    buffer = ctypes.create_unicode_buffer(32768)
    length = ctypes.windll.kernel32.GetShortPathNameW(str(directory), buffer, len(buffer))
    if not 0 < length < len(buffer) or Path(buffer.value) == directory:
        pytest.skip("Short filenames not enabled on this volume")
    alias = Path(buffer.value)
    root = alias.resolve(strict=True)
    assert not list(root.iterdir())
    (root / "app.bin").write_bytes(b"fixture")
    with pytest.raises(ValueError):
        builder.plain(alias / "app.bin")
    assert builder.plain(root / "app.bin") == directory.resolve() / "app.bin"
