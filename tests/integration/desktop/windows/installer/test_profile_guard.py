"""Exercise the real Windows preflight without starting MSI or looking up a user profile."""

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows .NET Framework x64")
SETUP = Path(__file__).resolve().parents[5] / "deploy/windows/installer/Setup.cs"


@pytest.fixture(scope="module")
def guard(tmp_path_factory):
    folder = tmp_path_factory.mktemp("profile-check")
    source = folder / "Probe.cs"
    source.write_text(
        """
using System;
using System.IO;
internal static class Config {
    internal const string Version = "0.1.6", Product = "", Inventory = "",
        PackageHash = "", RuntimeHash = "",
        Publisher = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        PostgresMajor = "17";
}
internal static class Probe {
    static int Main(string[] args) {
        try {
            using (var guard = Setup.LockProfile(args[0])) {
                string marker = Path.Combine(args[0], "instance.lock");
                if (!File.Exists(marker)) return 0;
                try {
                    using (File.OpenRead(marker)) { return 11; }
                } catch (IOException) { return 0; }
            }
        } catch (InvalidOperationException) { return 3; }
    }
}
""",
        encoding="utf-8",
    )
    exe = folder / "Probe.exe"
    compiler = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    subprocess.run(
        [
            compiler,
            "/nologo",
            "/target:exe",
            "/main:Probe",
            "/platform:x64",
            "/warnaserror+",
            "/codepage:65001",
            "/reference:System.Web.Extensions.dll",
            "/reference:System.Windows.Forms.dll",
            "/reference:System.Drawing.dll",
            "/reference:Microsoft.CSharp.dll",
            f"/out:{exe}",
            source,
            SETUP,
        ],
        check=True,
        timeout=60,
    )
    return exe


def probe(guard, home, blocked):
    before = {p: p.read_bytes() for p in home.rglob("*") if p.is_file()}
    result = subprocess.run([guard, home], timeout=15)
    assert result.returncode == (3 if blocked else 0)
    assert before == {p: p.read_bytes() for p in home.rglob("*") if p.is_file()}


@pytest.mark.parametrize(
    ("name", "data", "blocked"),
    [
        ("role", "center", False),
        ("role", "receiving", True),
        ("recovery.json", "{}", True),
        ("removal-pending.json", "{}", True),
        ("incoming.sccmove", "demo", True),
        ("outgoing.sccmove", "demo", True),
        ("update.json", "{}", False),
        ("update.json", '{"active":null,"result":"rolled_back"}', False),
        ("update.json", '{"trial":"pending"}', True),
        ("update.json", '{"unexpected":true}', True),
        ("update.json", '{"active":"../other","result":"rolled_back"}', True),
        ("update.json", "unfinished", True),
        ("update.json", " " * 4097, True),
    ],
)
def test_pending_work(guard, tmp_path, name, data, blocked):
    (tmp_path / "instance.lock").write_bytes(b"0")
    (tmp_path / name).write_text(data, encoding="utf-8")
    probe(guard, tmp_path, blocked)


def test_empty_and_retired_profiles(guard, tmp_path):
    home = tmp_path / "Центр"
    probe(guard, home, False)
    assert not home.exists()
    home.mkdir()
    (home / "role").write_bytes(b"retired")
    (home / "outgoing.sccmove").write_bytes(b"demo")
    probe(guard, home, False)


def test_busy_profile(guard, tmp_path):
    marker = tmp_path / "instance.lock"
    marker.write_bytes(b"0")
    with marker.open("rb"):
        probe(guard, tmp_path, True)
    probe(guard, tmp_path, False)


@pytest.mark.parametrize("case", ["ok", "other-key", "major", "tampered", "missing"])
def test_active_core(guard, tmp_path, case):
    doc = {
        "updates": {"publisher": ("b" if case == "other-key" else "a") * 64},
        "versions": {
            "postgres": "postgres (PostgreSQL) 16.1"
            if case == "major"
            else "postgres (PostgreSQL) 17.11"
        },
    }
    raw = json.dumps(doc).encode()
    digest = hashlib.sha256(raw).hexdigest()
    kit = tmp_path / ("release-" + digest)
    kit.mkdir()
    if case != "missing":
        (kit / "manifest.json").write_bytes(raw + (b" " if case == "tampered" else b""))
    record = {"active": digest, "accepted": "f" * 32, "result": "updated"}
    (tmp_path / "update.json").write_text(json.dumps(record))
    probe(guard, tmp_path, case != "ok")
