"""Exercise the actual setup window only in a clean, disposable GitHub-hosted VM."""

import argparse
import ctypes
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from ctypes import wintypes
from pathlib import Path


def hosted():
    expected = {
        "RUNNER_ENVIRONMENT": "github-hosted",
        "RUNNER_OS": "Windows",
        "RUNNER_ARCH": "X64",
        "GITHUB_ACTIONS": "true",
        "GITHUB_REPOSITORY": "danilsdk/syncthing-control-center",
        "GITHUB_EVENT_NAME": "pull_request",
    }
    return sys.platform == "win32" and all(os.environ.get(k) == v for k, v in expected.items())


if __name__ != "__main__" or not hosted():
    raise SystemExit("This lifecycle test requires a disposable GitHub-hosted Windows PR runner.")

import msilib  # noqa: E402
import winreg  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_setup import build, extract, require, verify  # noqa: E402

BASE = Path(os.environ["LOCALAPPDATA"])
ROOT = BASE / "Programs" / build.FOLDER
PROFILE = BASE / "SCC Preview A45"
MENU = Path(os.environ["APPDATA"]) / "Microsoft/Windows/Start Menu/Programs/SCC Preview.lnk"
KEY = r"Software\SCC\DesktopPreview"
URL = (
    "https://msedge.sf.dl.delivery.mp.microsoft.com/filestreamingservice/"
    "files/dce095bb-66f3-4fd6-b0f0-fe4592ee7bc4/" + build.RUNTIME
)
USER = ctypes.WinDLL("user32", use_last_error=True)
CALLBACK = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
SEND = USER.SendMessageTimeoutW
SEND.argtypes = [
    wintypes.HWND,
    wintypes.UINT,
    wintypes.WPARAM,
    wintypes.LPARAM,
    wintypes.UINT,
    wintypes.UINT,
    ctypes.POINTER(ctypes.c_size_t),
]


def value(key, name):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as entry:
            return winreg.QueryValueEx(entry, name)[0]
    except FileNotFoundError:
        return None


def controls(pid):
    result = {}

    @CALLBACK
    def child(hwnd, _):
        if USER.IsWindowVisible(hwnd):
            buffer = ctypes.create_unicode_buffer(512)
            length = ctypes.c_size_t()
            if SEND(hwnd, 13, len(buffer), ctypes.addressof(buffer), 2, 700, ctypes.byref(length)):
                result[buffer.value] = hwnd
        return True

    @CALLBACK
    def window(hwnd, _):
        owner = wintypes.DWORD()
        USER.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid and USER.IsWindowVisible(hwnd):
            USER.EnumChildWindows(hwnd, child, 0)
        return True

    USER.EnumWindows(window, 0)
    return result


def click(proc, caption):
    deadline = time.monotonic() + 210
    while time.monotonic() < deadline and proc.poll() is None:
        handles = controls(proc.pid)
        if caption in handles and USER.IsWindowEnabled(handles[caption]):
            require(USER.PostMessageW(handles[caption], 0x00F5, 0, 0), "Setup click failed")
            return
        if "Закрыть" in handles and caption != "Закрыть":
            # Never include paths or arbitrary text from a captured window.
            for label in handles:
                if label.startswith("Windows Installer вернул код "):
                    code = label.split()[4].rstrip(".")
                    if code.isdigit():
                        raise RuntimeError(f"MSI failure {code}")
            raise RuntimeError("Installer rejected the package or the postcondition")
        if "Установить с WebView2" in handles:
            raise RuntimeError("Preinstalled WebView2 required on this runner")
        time.sleep(0.35)
    raise RuntimeError("Expected preview control was not reached")


def install(folder, expected=0):
    proc = subprocess.Popen([folder / build.SETUP])
    try:
        if expected == 2:
            click(proc, "Отмена")
        else:
            click(proc, "Установить SCC")
            click(proc, "Готово" if expected == 0 else "Закрыть")
        require(proc.wait(timeout=30) == expected, "Wrong installer exit status")
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=10)


def product_name(product):
    # The per-user MSI registration is not necessarily a raw HKCU Uninstall key.
    # Ask Windows Installer for this exact ProductCode in the unmanaged user context.
    query = ctypes.WinDLL("msi", use_last_error=True).MsiGetProductInfoExW
    query.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.LPCWSTR,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    query.restype = wintypes.UINT
    name = ctypes.create_unicode_buffer(512)
    count = wintypes.DWORD(len(name))
    result = query(product, None, 2, "InstalledProductName", name, ctypes.byref(count))
    if result == 1605:  # ERROR_UNKNOWN_PRODUCT
        return None
    require(result == 0, f"MSI failure {result}")
    return name.value


def programs_entry():
    # Keep the enumeration inside the disposable VM. Never log the list.
    command = r"""
$ErrorActionPreference = 'Stop'
$shell = New-Object -ComObject Shell.Application
$folder = $shell.NameSpace('shell:ChangeRemoveProgramsFolder')
if (!$folder) {exit 2}
foreach ($item in $folder.Items()) {
    if ($item.Name -eq $env:SCC_EXPECTED_APP) {exit 0}
}
exit 3
"""
    result = subprocess.run(
        ["pwsh.exe", "-NoProfile", "-NonInteractive", "-Command", command],
        env=dict(os.environ, SCC_EXPECTED_APP=build.NAME),
        timeout=45,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return result.returncode


def inventory(product, marker):
    require(value(KEY, "Product") == product and MENU.is_file(), "Missing product or shortcut")
    require(product_name(product) == build.NAME, "Missing Apps entry")
    require(marker.read_bytes() == b"demo fixture", "Changed profile marker")
    return build.digest(ROOT / build.INDEX)


def uninstall(product):
    require(value(KEY, "Product") == product, "Refuse removal of unexpected product")
    subprocess.run(
        [
            Path(os.environ["SystemRoot"]) / "System32/msiexec.exe",
            "/x",
            product,
            "/qn",
            "/norestart",
        ],
        check=True,
        timeout=240,
    )
    require(
        not MENU.exists()
        and not (ROOT / "SCC.exe").exists()
        and value(KEY, "Product") is None
        and product_name(product) is None,
        "Incomplete unregistration",
    )


def forced_rollback(stage, second, first_product):
    # A test-only copy of the newer MSI fails after the old product was removed.
    # Require the old product to be detected before triggering the failure.
    broken = stage / "Rollback.msi"
    extract(second / build.SETUP, broken)
    db = msilib.OpenDatabase(str(broken), msilib.MSIDBOPEN_TRANSACT)
    msilib.add_data(db, "CustomAction", [("FailPreview", 19, None, "SCC TEST ROLLBACK")])
    msilib.add_data(db, "InstallExecuteSequence", [("FailPreview", "SCCOLDER", 4090)])
    summary = db.GetSummaryInformation(1)
    summary.SetProperty(msilib.PID_REVNUMBER, msilib.gen_uuid())
    summary.Persist()
    del summary
    db.Commit()
    del db
    log = stage / "private.log"
    proc = subprocess.run(
        [
            Path(os.environ["SystemRoot"]) / "System32/msiexec.exe",
            "/i",
            str(broken),
            "/qn",
            "/norestart",
            "/L*v",
            str(log),
        ],
        timeout=240,
    )
    detail = log.read_bytes().replace(b"\0", b"")
    require(proc.returncode == 1603, f"MSI failure {proc.returncode}")
    require(b"SCC TEST ROLLBACK" in detail, "Injected failure was not reached")
    require(b"RemoveExistingProducts. Return value 1" in detail, "Removal did not complete")
    require(value(KEY, "Product") == first_product, "MSI rollback was not observed")


def launch():
    # The job ends on this disposable machine. The OS shortcut is the only entry point.
    os.startfile(MENU)
    script = r"""
$ErrorActionPreference = 'Stop'
$title = 'Syncthing Control Center · Тестовый профиль на этом компьютере'
for ($i=0; $i -lt 100; $i++) {
    Start-Sleep -Milliseconds 500
    $p = Get-Process -Name SCC -ErrorAction SilentlyContinue | Where-Object Path -eq $env:SCC_HOST
    if (!$p) {continue}
    if ($p.MainWindowHandle -ne 0 -and $p.MainWindowTitle -ceq $title -and
        $p.Path -eq $env:SCC_HOST) {
        $children=Get-CimInstance Win32_Process -Filter "ParentProcessId = $($p.Id)"
        if ($children.Name -contains 'msedgewebview2.exe') {exit 0}
    }
}
exit 1
"""
    subprocess.run(
        ["pwsh.exe", "-NoProfile", "-NonInteractive", "-Command", script],
        env=dict(os.environ, SCC_HOST=str(ROOT / "SCC.exe")),
        check=True,
        timeout=90,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )


def run(kit, host, stage):
    require(
        not any(p.exists() or p.is_symlink() or p.is_junction() for p in (ROOT, MENU, PROFILE))
        and value(KEY, "Product") is None,
        "VM already used",
    )
    app = stage / "Preview"
    subprocess.run(
        [
            "pwsh.exe",
            "-NoProfile",
            "-NonInteractive",
            "-File",
            host / "deploy/windows/build-app.ps1",
            "-Output",
            app,
            "-Preview",
        ],
        check=True,
        timeout=180,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    runtime = stage / build.RUNTIME
    with urllib.request.urlopen(URL, timeout=90) as response, runtime.open("xb") as file:
        while piece := response.read(1024 * 1024):
            require(file.tell() + len(piece) <= 320 * 1024 * 1024, "Unexpected runtime length")
            file.write(piece)
    require(build.digest(runtime) == build.RUNTIME_SHA, "Unexpected WebView2 archive")
    first, second = stage / "One", stage / "Two"
    products = []
    for number, folder in enumerate((first, second), 1):
        build.build(kit, app, runtime, folder, number)
        products.append(json.loads((folder / "versions.json").read_bytes())["product"])
    verify(first, kit, app)
    old, new = products
    print("PASS installer resources and image", flush=True)
    install(first, 2)
    require(
        not ROOT.exists() and not MENU.exists() and value(KEY, "Product") is None,
        "Cancel changed Windows",
    )
    PROFILE.mkdir()
    marker = PROFILE / "demo-only.txt"
    marker.write_bytes(b"demo fixture")
    install(first)
    before = inventory(old, marker)
    visible = programs_entry()
    print("PASS installer UI, cancel, Apps and Start menu registration", flush=True)
    # Keep both the installed product and the pending maintenance evidence intact.
    pending = PROFILE / "recovery.json"
    with pending.open("xb") as file:
        file.write(b"unfinished test recovery")
    install(second, 1)
    require(pending.read_bytes() == b"unfinished test recovery", "Changed recovery journal")
    require(inventory(old, marker) == before, "Upgrade during recovery")
    pending.unlink()
    lock = PROFILE / "instance.lock"
    with lock.open("xb") as file:
        file.write(b"0")
    with lock.open("rb"):
        install(second, 1)
        require(inventory(old, marker) == before, "Upgrade with a busy profile")
    require(lock.read_bytes() == b"0", "Changed profile lock")
    foreign = ROOT / "unmanaged.txt"
    foreign.write_bytes(b"keep")
    install(second, 1)
    require(
        foreign.read_bytes() == b"keep" and inventory(old, marker) == before, "Unowned data changed"
    )
    foreign.unlink()
    forced_rollback(stage, second, old)
    require(inventory(old, marker) == before, "Lost previous installation")
    for line in (ROOT / build.INDEX).read_text(encoding="ascii").splitlines():
        require(build.digest(ROOT / line[65:]) == line[:64], "Rollback damaged a file")
    print("PASS installer ownership refusal and real MSI rollback", flush=True)
    install(second)
    inventory(new, marker)
    install(first, 1)
    inventory(new, marker)
    print("PASS installer upgrade and downgrade refusal", flush=True)
    foreign.write_bytes(b"keep")
    uninstall(new)
    gone = programs_entry()
    require(
        marker.read_bytes() == b"demo fixture" and foreign.read_bytes() == b"keep",
        "Uninstall removed unrelated data",
    )
    install(second, 1)
    require(foreign.read_bytes() == b"keep" and not MENU.exists(), "Foreign directory reused")
    foreign.unlink()
    install(second)
    inventory(new, marker)
    print("PASS installer uninstall, foreign file and profile preservation, reinstall", flush=True)
    visible_again = programs_entry()
    launch()
    require(visible == 0, "Program missing from the installed application list")
    require(gone == 3, "Program still visible after uninstall")
    require(visible_again == 0, "Program missing after reinstall")
    print("PASS installer Start menu shortcut launched installed SCC with WebView2", flush=True)


parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--kit", type=Path, required=True)
parser.add_argument("--host", type=Path, required=True)
args = parser.parse_args()
try:
    with tempfile.TemporaryDirectory(prefix="scc-installer-") as work:
        # Hosted Windows can return an 8.3 alias for TEMP. Canonicalize only
        # our new empty directory, before adding any inputs or programs.
        stage = Path(work).resolve(strict=True)
        require(not any(stage.iterdir()), "Expected an unused temporary directory")
        run(args.kit.resolve(strict=True), args.host.resolve(strict=True), stage)
except Exception as failure:
    import traceback

    frames = traceback.extract_tb(failure.__traceback__)
    for frame in frames[:-1]:
        if Path(frame.filename).name in {
            "build_windows_installer.py",
            "check_setup.py",
            "check_runner.py",
        }:
            print(f"FAIL installer RuntimeError at line {frame.lineno}", flush=True)
    frame = frames[-1]
    reason = type(failure).__name__
    if isinstance(failure, RuntimeError) and str(failure).startswith("MSI failure "):
        reason = str(failure)
    print(f"FAIL installer {reason} at line {frame.lineno}", flush=True)
    raise SystemExit(1) from None
