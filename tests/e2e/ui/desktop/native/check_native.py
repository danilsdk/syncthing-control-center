"""Build the native host and run its own isolated lab, never a browser substitute."""

import argparse
import base64
import hashlib
import json
import os
import platform
import re
import secrets
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
from contextlib import contextmanager, nullcontext
from pathlib import Path

ROOT = Path(__file__).resolve().parents[5]
ENGINES = {("Windows", "amd64"): "WebView2", ("Darwin", "arm64"): "WKWebView"}
PG_VERSION = "17.11.0-beta.19"
PG = {
    "WebView2": (
        "windows-x64",
        "z1/SIyBulCYPWYsLWDkgniAYqSd2KBc48zwPOPpyu2YGYIoQ5kRCU6bEJ2q/lcsBuseAdWAn1lBg7KiI/pIg4Q==",
    ),
    "WKWebView": (
        "darwin-arm64",
        "t7SxepOERtwqrkt0lfqLWjeDdYoOvjYRuVFVke7vYJ7XSxMq1sRLRekG6zvcN/zm46XouzXkmrd/E5/RPhlAvw==",
    ),
}
CORE = (
    "Handshake, denial, owner, 10 launches and renderer replacement OK",
    "New port, generation, same profile and account OK",
    "Device without a database and recovery before API readiness OK",
    "No browser request in foreground, background or repeated entry points",
)
WINDOWS = (
    "window",
    "device",
    "invitation",
    "window",
    "center",
    "recovery",
    "window",
    "center",
    "managed",
    "owner",
    "panel",
    "devices-active",
    "private",
    "theme-saved",
    "maintenance-open",
    "minimized",
    *("activated",) * 10,
    "window",
    "login",
    "window",
    "renderer-exit",
    "renderer-restored",
    "new-port",
    "window",
    "reader-panel",
    "observer-denied",
)
MAC = (
    "window",
    "device",
    "invitation",
    "window",
    "center",
    "recovery",
    "window",
    "center",
    "managed",
    "login-field",
    "keyboard-input",
    "keyboard-focus",
    "owner",
    "panel",
    "devices-active",
    "file-field",
    "file-dialog",
    "file-cancelled",
    "zoom",
    "resize",
    "focus",
    "theme-saved",
    *("reactivated",) * 10,
    "window",
    "login",
    "window",
    "termination-callback",
    "view-restored",
    "new-port",
    "window",
    "reader-panel",
    "observer-denied",
)


class CheckFailed(RuntimeError):
    """Only fixed diagnostic labels from this module are safe to print."""


def report(line):
    print(line, flush=True)
    if path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(path).open("a", encoding="utf-8") as out:
            out.write(f"- {line}\n")


def require_order(lines, expected):
    remaining = iter(lines)
    for label in expected:
        if label not in remaining:
            raise CheckFailed(f"Missing or out-of-order event: {label}")


def check_events(engine, output, *, menu=False):
    events = []
    timings = {}
    for line in output.splitlines():
        event = re.fullmatch(
            r"(?:(?:device|broken|center|observer|reconnect) )?([\w-]+) ([0-9]{1,7})ms", line
        )
        if event:
            if event[1].startswith("timeout") or event[1].endswith("Exception"):
                raise CheckFailed("The native test recorded a failure")
            events.append(event[1])
            if event[1] in ("window", "reactivated"):
                timings.setdefault(event[1], []).append(int(event[2]))
    require_order(events, WINDOWS if engine == "WebView2" else MAC)
    if menu:
        require_order(
            events,
            ("theme-saved", "menu-owner", "reactivated", "observer-denied", "menu-observer-denied"),
        )
        if engine != "WKWebView" or any(
            events.count(label) != 1 for label in ("menu-owner", "menu-observer-denied")
        ):
            raise CheckFailed("Invalid menu authorization evidence")
    if len(timings["window"]) != 6:
        raise CheckFailed("Unexpected number of native window launches")
    if engine == "WebView2":
        # The host can issue extra focus signals on retry. Count the ten
        # measured process launches, not those unrelated activations.
        rows = [line for line in output.splitlines() if line.startswith("Focus ms:")]
        if len(rows) != 1 or not re.fullmatch(
            r"Focus ms: \[[0-9]{1,5}(?:, [0-9]{1,5}){9}\]", rows[0]
        ):
            raise CheckFailed("Expected ten WebView2 activation times")
        maximum = max(map(int, re.findall(r"[0-9]+", rows[0])))
        report(
            f"WebView2 main to first window: {timings['window'][0]}ms. "
            f"Activation maximum of 10: {maximum}ms"
        )
    else:
        if len(timings["reactivated"]) != 10:
            raise CheckFailed("Unexpected window or reactivation count")
        report(
            f"WKWebView main to first window: {timings['window'][0]}ms. "
            f"Reopen handler maximum of 10: {max(timings['reactivated'])}ms"
        )


SETUP = (
    "PASS installer resources and image",
    "PASS installer UI, cancel, Apps and Start menu registration",
    "PASS installer ownership refusal and real MSI rollback",
    "PASS installer upgrade and downgrade refusal",
    "PASS installer uninstall, foreign file and profile preservation, reinstall",
    "PASS installer Start menu shortcut launched installed SCC with WebView2",
)


def build_preview_kit(work):
    # Reuse the verified dependencies. Keep the primary window exercise on this checkout.
    source = ROOT / ".scc-maintenance"
    kit = work / "preview-kit"
    (python,) = (p for p in (work / "python").glob("cpython-3.12.16-*") if not p.is_symlink())
    run(
        "A47 compatible installer core",
        sys.executable,
        source / "scripts/build_installer.py",
        "--python-root",
        python,
        "--postgres-root",
        work / "package/native",
        "--output",
        kit,
        "--publisher-key",
        work / "lab.pub",
    )
    run(
        "A47 offline bundle",
        sys.executable,
        source / "deploy/installer/bundle.py",
        kit,
        work / "syncthing.zip",
    )
    digest = hashlib.sha256((kit / "manifest.json").read_bytes()).hexdigest()
    report(f"Separate A47 installer kit SHA-256: {digest}")
    return kit


IMAGE = (
    "AD HOC TEST ONLY",
    "PASS macOS test image built and verified",
    "PASS macOS copied bundle after eject",
    "PASS macOS installed app and desktop descriptor",
    "PASS macOS reopened same window and service",
    "PASS macOS first-run state, shutdown and unchanged app",
    "PASS macOS changed UI rejected by signature and manifest",
)


def image_on_runner(host, kit, digest):
    if host != ROOT / ".scc-mac" or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted":
        raise CheckFailed("DMG checks require a fresh hosted Mac checkout")
    output = run(
        "macOS desktop image",
        sys.executable,
        "-I",
        "-B",
        ROOT / ".scc-distribution/tests/e2e/ui/macos/distribution/check_image.py",
        "--kit",
        kit,
        "--manifest-sha256",
        digest,
        "--window-root",
        host / "deploy/macos",
        "--finder-root",
        ROOT / ".scc-finder/deploy/macos",
        timeout=850,
    ).splitlines()
    if tuple(line for line in output if line in IMAGE) != IMAGE:
        raise CheckFailed("Missing, repeated or out-of-order DMG stage")
    for prefix in ("Signed core manifest SHA-256: ", "DMG SHA-256: "):
        matches = [line for line in output if line.startswith(prefix)]
        if len(matches) != 1 or not re.fullmatch(r"[a-f0-9]{64}", matches[0][len(prefix) :]):
            raise CheckFailed("Missing or ambiguous DMG checksum")
        report(matches[0])
    for event in IMAGE:
        report(event)
    report("NOT TESTED: Developer ID, notarization, Gatekeeper, clicks in Finder or Dock")


def preview_on_runner(kit):
    if os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted":
        raise CheckFailed("Installer checks require a fresh hosted runner")
    output = run(
        "Windows installer",
        sys.executable,
        "-I",
        "-X",
        "utf8",
        ROOT / ".scc-setup/tests/integration/desktop/windows/installer/check_runner.py",
        "--kit",
        kit,
        "--host",
        ROOT / ".scc-preview",
        timeout=1100,
    )
    require_order(output.splitlines(), SETUP)
    for event in SETUP:
        report(event)


def check_peer_evidence(output):
    rows = [line for line in output.splitlines() if line.startswith("peer-")]
    center = (
        "login folder source choose preview request written done list "
        "version fetch directory accept saved restored passed"
    )
    device = "offer allow written read receipt passed"
    expected = [f"peer-center {event}" for event in center.split()]
    expected += [f"peer-device {event}" for event in device.split()]
    if rows != [*expected, "peer-readback 756000"]:
        raise CheckFailed("Missing or repeated paired WKWebView evidence")


def source_counts(output):
    rows = [line for line in output.splitlines() if line.startswith("lookup ")]
    match = re.fullmatch(r"lookup source ([1-4])\nlookup list ([1-4])", "\n".join(rows))
    if not match:
        raise CheckFailed("Missing or invalid source check counts")
    return match[1], match[2]


def diagnostic(output):
    """Reconstruct locations from an allowlist. No arbitrary child output in CI."""
    locations = []
    for line in output.splitlines():
        if match := re.search(
            r"[/\\](Main|Channel|Lab|PeerLab|DesktopSystem|RequestNotice|LoginSetting|"
            r"SystemAccess|SystemLab|DiagnosticSave|"
            r"LaunchProbe|TransferSave)\.swift:([0-9]{1,5}):([0-9]{1,4}): error:",
            line,
        ):
            locations.append(f"{match[1]}.swift:{match[2]}:{match[3]}")
        elif match := re.fullmatch(
            r"peer-(center|device) ((?:timeout-)?(?:login|folder|source|choose|preview|request|"
            r"written|done|list|version|fetch|directory|accept|saved|restored|passed|offer|"
            r"allow|read|receipt))",
            line,
        ):
            locations.append(f"{match[1]} {match[2]}")
        elif match := re.search(
            r"[/\\](check_runtime|check_restart|check_input|check_window|check_pairing|build|"
            r"check_peer_windows|check_direct|check_peer_tls|check_peer|peer_dialogs|"
            r"check_windows_picker|check_save_picker|"
            r'check_image|image|package)\.py", '
            r"line ([0-9]{1,5})\b",
            line,
        ):
            locations.append(f"{match[1]}.py:{match[2]}")
        elif match := re.match(
            r"^(AssertionError|RuntimeError|TimeoutError|PermissionError|FileNotFoundError|"
            r"UnicodeEncodeError|UnicodeDecodeError|ModuleNotFoundError|OSError)(?::|$)",
            line,
        ):
            locations.append(match[1])
        elif match := re.fullmatch(
            r"check_native.CheckFailed: WebView2 input stopped after "
            r"(startup|choose|narrow|zoom|restore|initial-focus|tab|reverse|refocus|"
            r"denied|host-denied|enter)",
            line,
        ):
            locations.append(f"input after {match[1]}")
        elif line in IMAGE:
            locations.append(f"image step {IMAGE.index(line) + 1} passed")
        elif line in SETUP:
            locations.append(f"setup step {SETUP.index(line) + 1} passed")
        elif match := re.fullmatch(
            r"FAIL installer (RuntimeError|MSI failure \d{1,8}|[A-Za-z]+Error) at line (\d{1,5})",
            line,
        ):
            reason = match[1]
            if reason not in {
                "RuntimeError",
                "ValueError",
                "FileNotFoundError",
                "PermissionError",
                "CalledProcessError",
                "OSError",
                "TypeError",
                "URLError",
                "HTTPError",
                "TimeoutError",
            } and not reason.startswith("MSI failure "):
                reason = "installer error"
            locations.append(f"{reason} at line {match[2]}")
        elif line in CORE:
            locations.append(f"core step {CORE.index(line) + 1} passed")
        elif match := re.fullmatch(
            r"(?:(?:device|broken|center|observer|reconnect) )?([\w-]+) \d+ms", line
        ):
            if match[1].removeprefix("timeout-") in WINDOWS + MAC:
                locations.append(f"event {match[1]}")
    return ", ".join(locations[-10:])


def run(label, *command, timeout=600, runtime=None):
    report(f"RUN {label}")
    env = dict(os.environ)
    for key in ("PYTHONOPTIMIZE", "PYTHONPATH", "GITHUB_STEP_SUMMARY", "GITHUB_OUTPUT"):
        env.pop(key, None)
    if runtime:
        env["PYTHONPATH"] = str(runtime)
    try:
        result = subprocess.run(
            command,
            env=env,
            timeout=timeout,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise CheckFailed(f"{label} failed ({type(error).__name__})") from None
    output = result.stdout.decode("utf-8", errors="replace")
    if result.returncode:
        detail = diagnostic(output)
        suffix = f" ({detail})" if detail else ""
        raise CheckFailed(f"{label} exited with code {result.returncode}{suffix}")
    # Never print the child log. It can contain a profile path or a test session.
    return output


def download(url, target, algorithm, expected):
    checksum = hashlib.new(algorithm)
    with urllib.request.urlopen(url, timeout=90) as response, target.open("xb") as out:
        while chunk := response.read(1024 * 1024):
            if out.tell() + len(chunk) > 160 * 1024 * 1024:
                raise CheckFailed("Unexpected archive size")
            checksum.update(chunk)
            out.write(chunk)
    if checksum.digest() != expected:
        raise CheckFailed("Archive checksum mismatch")


def build_kit(engine, work, source, bundles):
    label, checksum = PG[engine]
    archive = work / "pg.tgz"
    report("RUN verify PostgreSQL and Syncthing archives")
    download(
        f"https://registry.npmjs.org/@embedded-postgres/{label}/-/{label}-{PG_VERSION}.tgz",
        archive,
        "sha512",
        base64.b64decode(checksum),
    )
    with tarfile.open(archive, "r:gz") as pg:
        for item in pg:
            if item.isfile() and item.name.startswith("package/native/"):
                pg.extract(item, work, filter="data")
    postgres = work / "package/native"
    if engine == "WKWebView":
        for name in ("initdb", "postgres", "pg_ctl"):
            (postgres / "bin" / name).chmod(0o755)
    release = json.loads((source / "deploy/syncthing/release.json").read_bytes())
    asset = release["assets"]["windows-amd64" if engine == "WebView2" else "macos-arm64"]
    syncthing = work / "syncthing.zip"
    download(asset["url"], syncthing, "sha256", bytes.fromhex(asset["sha256"]))
    runtimes = work / "python"
    run("portable CPython", "uv", "python", "install", "--no-bin", "-i", runtimes, "3.12.16")
    (python,) = (p for p in runtimes.glob("cpython-3.12.16-*") if not p.is_symlink())
    kit = bundles / "kit"
    options = []
    if engine == "WebView2":
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        # A fresh disposable publisher, never a project signing credential.
        signing = Ed25519PrivateKey.generate()
        (work / "lab.pub").write_bytes(signing.public_key().public_bytes_raw())
        options = ["--publisher-key", work / "lab.pub"]
    run(
        "desktop core",
        sys.executable,
        source / "scripts/build_installer.py",
        "--python-root",
        python,
        "--postgres-root",
        postgres,
        "--output",
        kit,
        *options,
    )
    run("offline bundle", sys.executable, source / "deploy/installer/bundle.py", kit, syncthing)
    if engine == "WebView2":
        private = work / "lab.key"
        private.write_bytes(signing.private_bytes_raw())
        try:
            result = run(
                "Windows default entry",
                sys.executable,
                source / "tests/integration/desktop/runtime/check_restart.py",
                kit,
                "--windows-default",
                "--lab-key",
                private,
                timeout=800,
            )
        finally:
            private.unlink(missing_ok=True)
        require_order(
            result.splitlines(),
            (
                "Default profile, startup registration and repeated desktop launch OK",
                "rolled_back verified in new generation, same account, API and worker",
                "updated verified in new generation, same account, API and worker",
            ),
        )
        report("PASS Windows default entry, child-only profile, startup, rollback and update")
    return kit


def graphical(engine):
    if engine == "WKWebView":
        return os.getuid() != 0 and Path("/dev/console").stat().st_uid == os.getuid()
    import ctypes

    user = ctypes.windll.user32
    user.OpenInputDesktop.restype = ctypes.c_void_p
    handle = user.OpenInputDesktop(0, False, 1)
    if not handle:
        return False
    user.CloseDesktop(ctypes.c_void_p(handle))
    return True


INPUT_PASS = "PASS WebView2 input, Tab and Shift+Tab, Enter, zoom, resize and notification denial"


def check_input(kit, sdk):
    output = run(
        "WebView2 keyboard and permission",
        sys.executable,
        "-I",
        "-B",
        Path(__file__).with_name("check_input.py"),
        kit,
        *(["--sdk", sdk] if sdk else []),
        timeout=300,
    )
    if output.splitlines().count(INPUT_PASS) != 1:
        raise CheckFailed("Missing or repeated WebView2 input result")
    report(INPUT_PASS)


def compile_host(engine, work, source, sdk):
    if engine == "WebView2":
        build = source / "deploy/windows/build-app.ps1"
        for name, flags in (("app", []), ("lab", ["-Lab"])):
            run(
                f"WebView2 {name}",
                "pwsh.exe",
                "-NoProfile",
                "-NonInteractive",
                "-File",
                build,
                "-Output",
                work / name,
                *flags,
                *(["-WebViewPackage", sdk] if sdk else []),
            )
            if not (work / name / "SCC.exe").is_file():
                raise CheckFailed("Missing WebView2 executable")
    else:
        build = source / "deploy/macos/window/build.py"
        for name, flags in (("app", []), ("lab", ["--lab"])):
            run(f"WKWebView {name}", sys.executable, build, "--compile-only", *flags)
    report(f"PASS {engine} release and lab compilation")


def attach_system_menu(host):
    if host != ROOT / ".scc-mac" or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted":
        raise CheckFailed("Menu integration requires the temporary Mac checkout")
    for path in (
        "deploy/macos/window/DesktopSystem.swift",
        "deploy/macos/window/DiagnosticSave.swift",
        "deploy/macos/window/TransferSave.swift",
        "deploy/macos/window/LoginSetting.swift",
        "deploy/macos/window/SystemAccess.swift",
        "deploy/macos/window/RequestNotice.swift",
        "tests/e2e/ui/macos/system/SystemLab.swift",
    ):
        source = ROOT / ".scc-menu" / path
        target = host / path
        if source.resolve() != source or target.resolve() != target:
            raise CheckFailed("Expected plain Swift source files")
        target.parent.mkdir(exist_ok=True, parents=True)
        with target.open("xb") as file:
            file.write(source.read_bytes())


def windows_sdk(work):
    # Share one verified SDK between the normal builds and the two lab hosts.
    # build-app.ps1 independently verifies the archive and each DLL signature.
    sdk = work / "webview.nupkg"
    version = "1.0.4402.50"
    download(
        "https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/"
        f"{version}/microsoft.web.webview2.{version}.nupkg",
        sdk,
        "sha256",
        bytes.fromhex("CE932A5FC2E49A050839434EEC3D31F8FF0B7CB8E2FFCC79CB541B256F4B1F2B"),
    )
    return sdk


def build_windows_lab(work, sdk, script, label):
    source = ROOT / "deploy/windows"
    target = work / "deploy/windows"
    shutil.copytree(source / "app", target / "app")
    shutil.copyfile(source / "build-app.ps1", target / "build-app.ps1")
    test = work / "tests/integration/desktop/windows/window"
    test.mkdir(parents=True)
    shutil.copyfile(script, test / "Lab.cs")
    run(
        label,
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


WINDOWS_PAIR = (
    "Paired on loopback. Observation alone cannot open a transfer.",
    "New two-party folder and inventory consent OK",
    "WebView2 files, both dialogs, cancel, HTTPS, readback and restored receipt OK",
)


def windows_files(stage, kit, sdk):
    files = ROOT / "tests/e2e/ui/desktop/files"
    exe = build_windows_lab(stage, sdk, files / "Lab.cs", "WebView2 paired host")
    result = run(
        "WebView2 paired files",
        sys.executable,
        "-I",
        "-B",
        files / "check_peer.py",
        kit,
        "--windows-exe",
        exe,
        "--webview-package",
        sdk,
        timeout=600,
    )
    if tuple(line for line in result.splitlines() if line in WINDOWS_PAIR) != WINDOWS_PAIR:
        raise CheckFailed("Missing or repeated paired WebView2 evidence")
    report(
        "PASS WebView2 pair: system dialogs, cancel, HTTPS both ways, restored receipt and bytes"
    )


def mac_files(stage, kit, host):
    native = ROOT / "tests/e2e/ui/desktop/native"
    target = stage / "deploy/macos/window"
    target.mkdir(parents=True)
    for name in ("Main.swift", "Channel.swift", "build.py"):
        original = host / "deploy/macos/window" / name
        if original.resolve() != original:
            raise CheckFailed("Expected plain B29 host sources")
        shutil.copyfile(original, target / name)
    lab = stage / "tests/e2e/ui/macos/window/Lab.swift"
    lab.parent.mkdir(parents=True)
    shutil.copyfile(native / "PeerLab.swift", lab)
    app = stage / "Peers.app"
    run(
        "WKWebView paired host",
        sys.executable,
        target / "build.py",
        "--kit",
        kit,
        "--output",
        app,
        "--lab",
    )
    result = run(
        "WKWebView paired files",
        sys.executable,
        native / "check_peer_windows.py",
        ROOT,
        app,
        timeout=600,
    )
    check_peer_evidence(result)
    before, after = source_counts(result)
    report(f"WKWebView source checks before send: {before}, before fetch: {after}")
    report("PASS WKWebView pair: HTTPS both ways, restored receipt, three 756000-byte files")
    report("NOT TESTED in paired WKWebView windows: system pickers")


def paired_files(engine, work, kit, digest, host, sdk):
    if host != ROOT and not (
        engine == "WKWebView"
        and host == ROOT / ".scc-mac"
        and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
    ):
        raise CheckFailed("Unexpected paired window host")
    if hashlib.sha256((kit / "manifest.json").read_bytes()).hexdigest() != digest:
        raise CheckFailed("Paired windows require the original manifest")
    stage = work / "peer"
    stage.mkdir()
    report(f"{engine} paired kit manifest SHA-256: {digest}")
    if engine == "WebView2":
        windows_files(stage, kit, sdk)
    else:
        mac_files(stage, kit, host)
    report("NOT TESTED in paired windows: installed apps or a physical network")


def exercise(engine, work, host, source, kit):
    runtime = source / "tests/integration/desktop/runtime"
    core = run("desktop runtime", sys.executable, runtime / "check_runtime.py", kit)
    require_order(core.splitlines(), CORE)
    if "Unrepresentable profile refused without a second database" in core.splitlines():
        report("PASS path refusal: no database created. Full lifecycle used a compatible name.")
    report("PASS core: entry points, no browser, denial, recovery and new port")
    if not graphical(engine):
        report(f"SKIPPED {engine} window: no interactive desktop. Run on a test computer.")
        return False
    if engine == "WebView2":
        script = host / "tests/integration/desktop/windows/window/check_window.py"
        args = [work / "lab/SCC.exe", kit]
    else:
        app = work / "SCC-Lab.app"
        run(
            "WKWebView lab bundle",
            sys.executable,
            host / "deploy/macos/window/build.py",
            "--kit",
            kit,
            "--output",
            app,
            "--lab",
        )
        script = host / "tests/e2e/ui/macos/window/check_window.py"
        args = [app]
    result = run(engine, sys.executable, script, *args, timeout=1000, runtime=runtime)
    menu = engine == "WKWebView" and (host / "deploy/macos/window/DesktopSystem.swift").is_file()
    check_events(engine, result, menu=menu)
    if menu:
        report("PASS WKWebView: native menu owner access and observer refusal")
        if (host / "deploy/macos/window/DiagnosticSave.swift").is_file():
            report("PASS WKWebView: save dialog cancelled, TXT bytes and conflicts checked")
        if (host / "deploy/macos/window/TransferSave.swift").is_file():
            report("PASS macOS file test: synthetic transfer bytes, conflicts and changed folders")
    report(f"PASS {engine}: device, recovery, center, owner, panel, reactivation and login")
    if engine == "WebView2":
        report("PASS WebView2: theme, renderer restart, port change and observer denial")
    else:
        report("PASS WKWebView: zoom, resize, focus, theme, port change and observer denial")
        report("PASS WKWebView: AppKit key events, Tab focus and native file dialog cancellation")
        report("NOT TESTED in WKWebView: choosing a file or completing a save from the panel")
        report("PASS WKWebView recovery after a simulated termination callback")
        report("NOT TESTED in WKWebView: actual WebKit process crash, Finder and Dock")
    return True


@contextmanager
def native_workspace(engine, *, windows_kit=False):
    """Retry transient Windows file locks without replacing a failed test's diagnosis."""
    if windows_kit:
        if os.name != "nt" or engine != "WebView2":
            raise CheckFailed("Unexpected Windows kit destination")
        # Windows initdb drops elevated privileges. Its DLLs need the same inherited
        # user access as installed files. Only disposable bundles go here. The test
        # signing key stays in the private workspace. Never adjust existing ACLs.
        root = Path(tempfile.gettempdir()).resolve() / ("scc-native-kit-" + secrets.token_hex(16))
        root.mkdir()

        def cleanup():
            shutil.rmtree(root)
    else:
        stage = tempfile.TemporaryDirectory(prefix="scc-native-")
        root = Path(stage.name).resolve()
        cleanup = stage.cleanup
    try:
        yield root
    finally:
        # A browser child can retain a DLL after the test host exits. Only retry
        # our own staging directory. Never rerun a test or terminate processes.
        failed = sys.exc_info()[0] is not None
        attempts = 21 if engine == "WebView2" else 1
        for attempt in range(attempts):
            try:
                cleanup()
                break
            except OSError as error:
                if isinstance(error, PermissionError) and attempt + 1 < attempts:
                    time.sleep(0.5)
                    continue
                message = f"Native workspace cleanup failed ({type(error).__name__})"
                if not failed:
                    raise CheckFailed(message) from None
                report(message)
                break


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", choices=ENGINES.values(), required=True)
    parser.add_argument("--preview-on-runner", action="store_true")
    parser.add_argument("--menu-on-runner", action="store_true")
    parser.add_argument("--image-on-runner", action="store_true")
    parser.add_argument("--kit", type=Path, help="Local full lab kit instead of a fresh CI build")
    parser.add_argument("--runtime", type=Path, default=ROOT)
    parser.add_argument("--host", type=Path, default=ROOT)
    parser.add_argument("--sdk", type=Path, help="Local WebView2 SDK archive")
    args = parser.parse_args()
    engine = args.engine
    if ENGINES.get((platform.system(), platform.machine().lower())) != engine or not __debug__:
        raise CheckFailed("Unexpected host architecture or disabled assertions")
    host, source = args.host.resolve(strict=True), args.runtime.resolve(strict=True)
    if host != ROOT or source != ROOT:
        report("INTEGRATION BUILD using separate source revisions, not a standalone release")
    # A full build always exercises the panel and runtime from this checkout.
    # Prebuilt kits and unrelated local host revisions can predate peer transfers.
    pair = not args.kit and source == ROOT and host in (ROOT, ROOT / ".scc-mac")
    if not pair:
        report("NOT TESTED: paired file transfer requires a full build of this revision")
    report("NOT TESTED automatically: physical keyboard, OS permissions, sleep and OS login")
    if engine == "WebView2":
        report("NOT TESTED in this job: OS scaling and physical keyboard")
        if not pair:
            report("NOT TESTED in this job: Windows file dialogs")
    with (
        native_workspace(engine) as work,
        (
            native_workspace(engine, windows_kit=True)
            if engine == "WebView2" and not args.kit
            else nullcontext(work)
        ) as bundles,
    ):
        sdk = args.sdk
        if pair and engine == "WebView2" and not sdk:
            sdk = windows_sdk(work)
        if args.menu_on_runner:
            if engine != "WKWebView":
                raise CheckFailed("Menu extension requires WKWebView")
            attach_system_menu(host)
        compile_host(engine, work, host, sdk)
        kit = (
            args.kit.resolve(strict=True) if args.kit else build_kit(engine, work, source, bundles)
        )
        with (kit / "manifest.json").open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        report(f"{engine} kit manifest SHA-256: {digest}")
        if args.image_on_runner:
            if not args.menu_on_runner or args.kit or source != ROOT:
                raise CheckFailed("Require a fresh Mac kit and the integrated system menu")
            # Keep the distribution input separate from runtime-created bytecode.
            pristine = shutil.copytree(kit, work / "image-input", symlinks=True)
        if pair:
            # Keep app packaging separate from runtime-created bytecode and DMG signing.
            pair_kit = shutil.copytree(kit, bundles / "peer-input", symlinks=True)
        passed = exercise(engine, work, host, source, kit)
        if engine == "WebView2" and passed:
            if host == ROOT:
                check_input(kit, sdk)
            else:
                report("NOT TESTED: keyboard and permissions on an alternate WebView2 host")
        if args.image_on_runner:
            if not passed:
                raise CheckFailed("Image tests require a working native Mac window")
            image_on_runner(host, pristine, digest)
        if pair and passed:
            paired_files(engine, work, pair_kit, digest, host, sdk)
        elif pair:
            report(f"SKIPPED {engine} pair: no working native window")
        if args.preview_on_runner:
            if engine != "WebView2" or not passed or args.kit or host != ROOT or source != ROOT:
                raise CheckFailed("Require a fresh Windows build with a working window")
            preview_on_runner(build_preview_kit(work))
        if output := os.environ.get("GITHUB_OUTPUT"):
            with Path(output).open("a", encoding="utf-8") as stream:
                stream.write(f"window={'passed' if passed else 'skipped'}\n")
        elif not passed:
            raise SystemExit(77)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        # Only exceptions with fixed text from this runner can be sent to a public job.
        report(
            f"FAIL {error}" if isinstance(error, CheckFailed) else f"FAIL {type(error).__name__}"
        )
        raise SystemExit(1) from None
