"""Measure the Windows lab window in a fresh SCC profile. Never accepts a profile."""

import argparse
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
REOPENS = 20

# PostgreSQL is started by pg_ctl, which exits before sampling. Seed the
# search with its postmaster as well as the actual window process.
SAMPLE = """
$ErrorActionPreference = 'Stop'
$frontier = @(__WINDOW__,__DATABASE__)
$seen = @{}
$columns = 'ProcessId','Name'
while ($frontier.Count) {
    $filter = ($frontier | ForEach-Object { "(ProcessId=$_ OR ParentProcessId=$_)" }) -join ' OR '
    $frontier = @()
    foreach ($row in Get-CimInstance Win32_Process -Filter $filter -Property $columns) {
        if (!$seen.ContainsKey($row.ProcessId)) {
            $seen[$row.ProcessId] = $row
            $frontier += $row.ProcessId
        }
    }
}
$counters = foreach ($row in $seen.Values) {
    $process = Get-Process -Id $row.ProcessId
    $process.Refresh()
    if ($row.Name -ne ($process.ProcessName + '.exe')) { throw 'Process changed' }
    [pscustomobject]@{
        ProcessId = $row.ProcessId
        Name = $row.Name
        WorkingSet64 = $process.WorkingSet64
        PrivateMemorySize64 = $process.PrivateMemorySize64
    }
}
ConvertTo-Json -Compress -InputObject @($counters)
"""


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def memory(rows, window, database):
    processes = {int(row["ProcessId"]): row["Name"].lower() for row in rows}
    require(
        len(processes) == len(rows)
        and processes.get(window) == "scc.exe"
        and processes.get(database) == "postgres.exe"
        and {"pythonw.exe", "msedgewebview2.exe", "syncthing.exe"} <= set(processes.values()),
        "Incomplete desktop process tree",
    )
    result = {"processes": len(processes)}
    for column, key in (
        ("WorkingSet64", "working_set_sum"),
        ("PrivateMemorySize64", "private_bytes"),
    ):
        values = [int(row[column]) for row in rows]
        require(all(value > 0 for value in values), "Missing process measurement")
        result[key] = sum(values)
    groups = {
        "scc.exe": "host",
        "pythonw.exe": "core",
        "python.exe": "core",
        "postgres.exe": "postgres",
        "syncthing.exe": "syncthing",
        "msedgewebview2.exe": "webview2",
    }
    totals = {}
    for row in rows:
        group = groups.get(row["Name"].lower(), "other")
        totals[group] = totals.get(group, 0) + int(row["PrivateMemorySize64"])
    result["private_by_component"] = totals
    return result


def powershell(*args):
    return subprocess.run(
        ["pwsh.exe", "-NoProfile", "-NonInteractive", *args],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW,
        timeout=120,
        check=True,
    ).stdout


def sample(window, database):
    command = SAMPLE.replace("__WINDOW__", str(int(window))).replace(
        "__DATABASE__", str(int(database))
    )
    return memory(json.loads(powershell("-Command", command)), window, database)


def timings(log, durations):
    events = []
    for line in log.splitlines():
        event = re.fullmatch(r"([a-z-]+) ([0-9]{1,7})ms", line)
        require(event, "Invalid window event")
        events.append((event[1], int(event[2])))
    stages = ("window", "connected", "center", "managed", "owner", "panel", "minimized")
    expected = list(stages) + ["activated"] * REOPENS
    require(not any(name.startswith("timeout") for name, _ in events), "Window timed out")
    observed = [name for name, _ in events if name in expected]
    require(observed == expected and len(durations) == REOPENS, "Missing or duplicate stage")
    require(all(a[1] <= b[1] for a, b in zip(events, events[1:], strict=False)), "Clock changed")
    by_name = dict(events)
    return {
        "window_ms": by_name["window"],
        "panel_ms": by_name["panel"],
        "reactivation_ms": durations,
    }


def measure(command, root, process):
    from check_runtime import descriptor, wait_for

    def log():
        return (root / "result").read_text("utf8")

    home = root / "profile"
    wait_for(lambda: process.poll() is not None or "minimized " in log(), 125)
    require(process.poll() is None, "Window closed before measurement")
    before = descriptor(home)

    def postgres():
        return int((home / "database/postmaster.pid").read_bytes().splitlines()[0])

    database = postgres()
    elapsed = []
    for count in range(1, REOPENS + 1):
        start = time.perf_counter()
        subprocess.run(command, timeout=8, check=True)
        wait_for(lambda count=count: log().count("activated ") >= count, 4)
        elapsed.append(round((time.perf_counter() - start) * 1000))
        require(
            process.poll() is None and descriptor(home) == before and postgres() == database,
            "Desktop generation or database changed",
        )
    snapshot = sample(process.pid, database)
    require(
        descriptor(home) == before and postgres() == database, "Service changed during sampling"
    )
    (root / "done").touch(exist_ok=False)
    require(process.wait(30) == 0, "Lab did not validate the panel")
    return {**timings(log(), elapsed), **snapshot}


def exercise(exe, kit, root):
    from check_runtime import Native, descriptor, wait_for

    home = root / "profile"
    owner = {"login": "demoowner", "password": secrets.token_hex(24)}
    (root / "lab").write_text(owner["password"], "ascii")
    command = [exe, kit, root, "center"]
    try:
        with subprocess.Popen(command) as process:
            try:
                result = measure(command, root, process)
            finally:
                (root / "done").touch()
    finally:
        if (home / "desktop.json").exists():
            client = Native(descriptor(home)).connect()
            if client.state()["stage"] == "ready":
                client.login(owner)
            client.change("stop")
            wait_for(lambda: not (home / "desktop.json").exists(), 120)
    wait_for(lambda: not (home / "database/postmaster.pid").exists(), 30)
    require((home / "desktop.id").is_file(), "Missing profile after shutdown")
    result["profile_bytes_after_stop"] = sum(
        p.stat().st_size for p in home.rglob("*") if p.is_file()
    )
    return result


def run(kit, sdk):
    require(os.name == "nt" and __debug__, "Requires an interactive Windows test session")
    import ctypes

    user = ctypes.windll.user32
    user.OpenInputDesktop.restype = ctypes.c_void_p
    desktop = user.OpenInputDesktop(0, False, 1)
    require(desktop, "Missing interactive desktop")
    user.CloseDesktop(ctypes.c_void_p(desktop))
    sys.path.insert(0, str(ROOT / "tests/integration/desktop/runtime"))
    import fastapi.responses  # noqa: F401

    digest = hashlib.sha256((kit / "manifest.json").read_bytes()).hexdigest()
    root = Path(tempfile.gettempdir()).resolve() / ("scc-window-" + secrets.token_hex(12))
    root.mkdir()
    try:
        powershell(
            "-File",
            ROOT / "deploy/windows/build-app.ps1",
            "-Output",
            root / "host",
            "-Lab",
            "-WebViewPackage",
            sdk,
        )
        result = exercise(root / "host/SCC.exe", kit, root)
    finally:
        if not (root / "profile/desktop.json").exists() and not any(root.rglob("postmaster.pid")):
            for attempt in range(21):
                try:
                    shutil.rmtree(root)
                    break
                except PermissionError:
                    if attempt == 20:
                        raise
                    time.sleep(0.5)
    return {"kit_manifest_sha256": digest, **result}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kit", type=Path)
    parser.add_argument("--sdk", type=Path, required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(run(args.kit.resolve(strict=True), args.sdk.resolve(strict=True))))
    except RuntimeError as error:
        raise SystemExit(str(error)) from None
    except Exception as error:
        raise SystemExit("Measurement failed: " + type(error).__name__) from None
