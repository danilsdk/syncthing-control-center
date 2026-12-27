"""Select two disposable directories or simulate an interrupted receipt on the device."""

import os
import runpy
import sys
import tempfile
from pathlib import Path

kit, home = map(Path, sys.argv[1:])
assert home.resolve().parent.parent == Path(tempfile.gettempdir()).resolve()
assert home.parent.name.startswith("scc-consent-") and home.name in {"center", "device"}
for name in list(os.environ):
    if name.startswith(("SCC_", "PG", "PYTHON", "UVICORN_")):
        del os.environ[name]
sys.path[:0] = [str(kit), str(kit / "library"), str(kit / "tls")]
import folder_exchange  # noqa: E402
from folder_choice import checked_directory  # noqa: E402
from lan_device import Device  # noqa: E402


def choose(state):
    assert state.isolated and state.home == home
    second = (home / "pause-permissions.json").exists()
    return checked_directory(state, home / ("share-second" if second else "share-demo"))


if home.name == "center":
    folder_exchange.pick = choose
else:
    request = Device.request

    def drop(self, op, **fields):
        if op == "pause-receipt" and (home / "interrupt").exists():
            assert fields["receipt"]["status"] == "applied"
            (home / "lost").touch()
            raise ConnectionError
        return request(self, op, **fields)

    Device.request = drop
sys.argv = [str(kit / "launcher.py"), "--isolated-profile", str(home), "--background"]
runpy.run_path(sys.argv[0], run_name="__main__")
