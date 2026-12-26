"""Test-only device launcher. Lose the first write acknowledgement until explicitly released."""

import os
import runpy
import sys
import tempfile
from pathlib import Path

kit, home = map(Path, sys.argv[1:])
assert home.parent.parent == Path(tempfile.gettempdir()).resolve()
assert home.parent.name.startswith("scc-consent-") and home.name == "device"
for name in list(os.environ):
    if name.startswith(("SCC_", "PG", "PYTHON", "UVICORN_")):
        del os.environ[name]
sys.path[:0] = [str(kit), str(kit / "library"), str(kit / "tls")]
from lan_device import Device  # noqa: E402

request = Device.request
lost = home / "disconnected"
restored = home / "restored"


def interrupt(self, op, **fields):
    reply = fields.get("reply")
    if (
        op == "share"
        and reply
        and reply["status"] == "ok"
        and "view" not in reply
        and not restored.exists()
    ):
        lost.touch()
    if lost.exists() and not restored.exists():
        raise ConnectionError
    return request(self, op, **fields)


Device.request = interrupt
sys.argv = [str(kit / "launcher.py"), "--isolated-profile", str(home), "--background"]
runpy.run_path(sys.argv[0], run_name="__main__")
