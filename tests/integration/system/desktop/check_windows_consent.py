"""Use the real Windows folder dialog at both ends of a disposable desktop share."""

import ctypes
import json
import os
import secrets
import shutil
import sys
import tempfile
import threading
from ctypes import wintypes
from pathlib import Path

TESTS = Path(__file__).resolve().parents[2]
DEMO = "Обмен SCC 例"


def dialog(target):
    """Run the existing native driver on a private desktop and keep its actual result."""
    import check_picker
    import folder_choice

    user = ctypes.WinDLL("user32", use_last_error=True)
    user.CreateDesktopW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPVOID,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
    ]
    user.CreateDesktopW.restype = wintypes.HANDLE
    user.SetThreadDesktop.argtypes = [wintypes.HANDLE]
    user.CloseDesktop.argtypes = [wintypes.HANDLE]
    desktop = user.CreateDesktopW("scc-" + secrets.token_hex(16), None, None, 0, 0xFF, None)
    if not desktop:
        raise ctypes.WinError(ctypes.get_last_error())
    windows = folder_choice._windows
    results = []
    completed = threading.Event()

    def observe():
        value = windows()
        results.append(value)
        return value

    def select():
        if not user.SetThreadDesktop(desktop):
            return
        folder_choice._windows = observe
        try:
            check_picker.select(target)
            completed.set()
        finally:
            folder_choice._windows = windows

    thread = threading.Thread(target=select, daemon=True)
    try:
        thread.start()
        thread.join(30)
        if thread.is_alive() or not completed.is_set() or results != [target]:
            raise RuntimeError("Unexpected Windows picker result")
        return results[0]
    finally:
        user.CloseDesktop(desktop)


def instrument():
    """Only override the automatic test-directory choice inside the isolated launcher."""
    if not __debug__ or os.name != "nt" or sys.argv[1:3] != ["--desktop", "--isolated-profile"]:
        raise ValueError("Isolated Windows desktop required")
    kit = Path(sys.argv[0]).resolve(strict=True).parent
    home = Path(sys.argv[3]).resolve(strict=True)
    if (
        home.parent.parent != Path(tempfile.gettempdir()).resolve()
        or not home.parent.name.startswith("scc-native-share-")
        or home.name not in ("center", "device")
    ):
        raise ValueError("Expected disposable share profile")
    sys.path[:0] = [
        str(TESTS / "desktop/windows/system"),
        str(kit),
        str(kit / "library"),
        str(kit / "tls"),
    ]
    import folder_exchange
    from folder_choice import checked_directory

    decisions = iter((None, home / DEMO))

    def choose(state):
        assert state.isolated and state.home == home
        target = next(decisions)
        selected = dialog(target)
        if selected is None:
            (home / "dialog-cancelled").touch(exist_ok=False)
            return None
        result = checked_directory(state, selected)
        (home / "dialog-accepted").touch(exist_ok=False)
        return result

    folder_exchange.pick = choose


def selection(client, profile, action, fields, phase):
    picker = "/setup/share/picker"
    endpoint = "/setup/share/" + action
    client.call(picker, fields | {"path": "unused"}, expected=409)
    client.call(endpoint, fields, expected=409)
    ticket = json.loads(client.call(picker, fields))
    headers = {"X-SCC-Picker": ticket["id"]}
    cancelled = json.loads(client.call(endpoint, fields, extra=headers))
    assert cancelled["phase"] == phase
    assert (profile / "dialog-cancelled").is_file()
    client.call(endpoint, fields, extra=headers, expected=409)
    assert not (profile / "dialog-accepted").exists()
    other = json.loads(client.call(picker, fields))
    assert other["id"] != ticket["id"]
    chosen = json.loads(client.call(endpoint, fields, extra={"X-SCC-Picker": other["id"]}))
    assert (profile / "dialog-accepted").is_file()
    return chosen


def exercise(kit, work):
    sys.path[:0] = [
        str(TESTS / "desktop/runtime"),
        str(TESTS / "desktop/windows/system"),
        str(TESTS / "pairing"),
        str(TESTS / "provisioning"),
    ]
    import check_runtime as runtime
    from check_apply import local_route
    from check_direct import share
    from check_system import connect_device

    home, remote = work / "center", work / "device"
    for profile in (home, remote):
        (profile / DEMO).mkdir(parents=True)
    owner = {"login": "demoowner", "password": secrets.token_hex(24)}
    original = runtime.PROBE
    marker = 'runpy.run_path(sys.argv[0], run_name="__main__")'
    assert original.count(marker) == 1
    hook = f'runpy.run_path({str(Path(__file__).resolve())!r})["instrument"]()'
    runtime.PROBE = original.replace(marker, hook + "\n" + marker)
    try:
        with runtime.run(kit, home) as center, runtime.run(kit, remote) as device:
            runtime.prepare(center, owner)
            device.change("device")
            runtime.wait_for(lambda: device.state()["stage"] == "invitation")
            connect_device(center, device, runtime.wait_for)
            (agent,) = json.loads(center.call("/api/agents"))["items"]
            fields = {"agent": agent["agent_id"], "control": True}
            runtime.wait_for(
                lambda: json.loads(center.call("/api/agents"))["items"][0]["observation_fresh"]
            )
            job = selection(center, home, "start", fields, "idle")
            print("PASS center cancellation, consumed ticket and Unicode picker", flush=True)
            op = job["operation"]
            runtime.wait_for(lambda: share(device)["phase"] == "offered")
            selected = selection(device, remote, "choose", {"operation": op}, "offered")
            print("PASS device cancellation, consumed ticket and Unicode picker", flush=True)
            share(device, "allow", operation=op, choice=selected["choice"], control=True)
            runtime.wait_for(lambda: share(center)["phase"] == "review")
            reviewed = share(center)
            result = share(center, "apply", operation=op, confirmation=reviewed["confirmation"])
            assert result["phase"] == "verified"
            runtime.wait_for(lambda: any(i["active"] for i in share(device)["controls"]))
            (binding,) = json.loads((home / "center-control.json").read_bytes())["grants"].values()
            print("PASS confirmed exchange and enabled observation", flush=True)
    finally:
        runtime.PROBE = original

    # Discovery is off. Wire only the isolated peer addresses after both profiles stop.
    local_route(home, remote, binding["target"]["device_id"])
    local_route(remote, home, binding["source"]["device_id"])
    data = secrets.token_bytes(8193)
    name = "Проверка 例.bin"
    (home / DEMO / name).write_bytes(data)
    with runtime.run(kit, home) as center, runtime.run(kit, remote) as device:
        runtime.wait_for(lambda: center.state()["stage"] == "ready")
        center.login(owner)
        runtime.wait_for(lambda: device.state()["link"] == "online")
        runtime.wait_for(lambda: (remote / DEMO / name).read_bytes() == data, 100)
        assert not (remote / "database").exists()
        print(
            "PASS both profiles restarted and received full file contents on loopback", flush=True
        )


def check(kit):
    if os.name != "nt" or not __debug__:
        raise ValueError("Windows and enabled assertions required")
    work = Path(tempfile.gettempdir()).resolve() / ("scc-native-share-" + secrets.token_hex(12))
    work.mkdir()
    try:
        exercise(kit, work)
    finally:
        if not any(work.rglob("desktop.json")) and not any(work.rglob("postmaster.pid")):
            shutil.rmtree(work)


if __name__ == "__main__":
    try:
        check(Path(sys.argv[1]).resolve(strict=True))
    except Exception as error:
        trace = error.__traceback__
        while trace.tb_next and trace.tb_next.tb_frame.f_code.co_filename == __file__:
            trace = trace.tb_next
        raise SystemExit(
            f"Picker flow failed at {trace.tb_lineno}: {type(error).__name__}"
        ) from None
