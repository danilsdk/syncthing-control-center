"""Run a private WebView2 test host against an empty, isolated desktop profile."""

import argparse
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[4]
sys.path[:0] = [str(ROOT / "tests/integration/desktop/runtime"), str(HERE)]
from check_native import INPUT_PASS, CheckFailed, graphical, native_workspace, run  # noqa: E402

STEPS = (
    "choose",
    "narrow",
    "zoom",
    "restore",
    "initial-focus",
    "tab",
    "reverse",
    "refocus",
    "denied",
    "host-denied",
    "enter",
)


def build(work, sdk):
    source = ROOT / "deploy/windows"
    target = work / "deploy/windows"
    shutil.copytree(source / "app", target / "app")
    shutil.copyfile(source / "build-app.ps1", target / "build-app.ps1")
    test = work / "tests/integration/desktop/windows/window"
    test.mkdir(parents=True)
    shutil.copyfile(HERE / "Lab.cs", test / "Lab.cs")
    run(
        "WebView2 input lab",
        "pwsh.exe",
        "-NoProfile",
        "-NonInteractive",
        "-File",
        target / "build-app.ps1",
        "-Output",
        work / "host",
        "-Lab",
        *(["-WebViewPackage", sdk] if sdk else []),
    )
    return work / "host/SCC.exe"


def verify(events):
    if tuple(events) != STEPS:
        prefix = []
        for expected, actual in zip(STEPS, events, strict=False):
            if actual != expected:
                break
            prefix.append(expected)
        raise CheckFailed("WebView2 input stopped after " + (prefix[-1] if prefix else "startup"))


def exercise(exe, kit, work):
    from check_runtime import Native, descriptor, launch, wait_for

    home = work / "profile"
    (work / "lab").touch(exist_ok=False)
    child = launch(kit, home)
    try:
        record = wait_for(lambda: descriptor(home))
        if Native(record).connect().state()["stage"] != "choose":
            raise CheckFailed("Missing initial wizard")
        result = subprocess.run(
            [exe, kit, work],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=100,
        )
        log = work / "steps"
        verify(log.read_text("utf-8").splitlines() if log.is_file() else [])
        if result.returncode or descriptor(home) != record:
            raise CheckFailed("Window or desktop generation changed")
        if Native(record).connect().state()["stage"] != "invitation":
            raise CheckFailed("Keyboard choice did not reach the core")
    finally:
        if child.poll() is None:
            try:
                if (home / "desktop.json").exists():
                    Native(descriptor(home)).connect().change("stop")
                    child.wait(60)
            finally:
                if child.poll() is None:
                    child.terminate()
                    child.wait(15)
    if child.returncode or (home / "desktop.json").exists() or (work / "browser-attempt").exists():
        raise CheckFailed("Unexpected browser or incomplete shutdown")


def check(kit, sdk):
    if os.name != "nt" or not __debug__ or not graphical("WebView2"):
        raise CheckFailed("This test requires an interactive Windows test session")
    # The independent test client needs the same dependencies as check_runtime.
    # Fail before any launcher is started if the test environment is incomplete.
    import fastapi.responses  # noqa: F401

    with native_workspace("WebView2") as stage:
        exe = build(stage, sdk)
        work = Path(tempfile.gettempdir()).resolve() / ("scc-input-" + secrets.token_hex(12))
        work.mkdir()
        try:
            exercise(exe, kit, work)
        finally:
            if not any(work.rglob("postmaster.pid")) and not any(work.rglob("desktop.json")):
                for attempt in range(21):
                    try:
                        shutil.rmtree(work)
                        break
                    except PermissionError:
                        if attempt == 20:
                            raise
                        time.sleep(0.5)
    print(INPUT_PASS)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kit", type=Path)
    parser.add_argument("--sdk", type=Path)
    args = parser.parse_args()
    check(args.kit.resolve(strict=True), args.sdk.resolve(strict=True) if args.sdk else None)
