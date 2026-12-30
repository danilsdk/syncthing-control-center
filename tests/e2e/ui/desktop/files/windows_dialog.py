"""Only the B32 lab process may replace isolated fixture lookup with a real picker."""

import importlib.util
import os
import re
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace


def install(kit, home):
    work = home.parent
    if (
        os.name != "nt"
        or home.name != "center"
        or work.parent != Path(tempfile.gettempdir()).resolve()
        or not re.fullmatch(r"scc-consent-files-[0-9a-f]{24}", work.name)
        or work.resolve(strict=True) != work
        or home.resolve(strict=True) != home
        or not (work / "native-picker").is_file()
    ):
        raise RuntimeError("Not a disposable desktop test")

    # Load the packaged implementation first. A46 supplies only the button
    # driver, which uses a private desktop and verifies the worker PID and TID.
    driver = (
        Path(__file__).resolve().parents[4] / "integration/desktop/import/check_windows_picker.py"
    )
    previous = sys.path[:]
    try:
        sys.path.insert(0, str(kit / "library"))
        from desktop import file_picker

        assert Path(file_picker.__file__).resolve() == kit / "library/desktop/file_picker.py"
        spec = importlib.util.spec_from_file_location("lab_dialog", driver)
        controls = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(controls)
    finally:
        sys.path[:] = previous

    native = file_picker.pick
    attempts = 0

    def choose(state):
        nonlocal attempts
        if not state.isolated or state.home != home or attempts >= 3:
            raise RuntimeError("Unexpected picker request")
        source = home / "import-demo/desktop-check.txt"
        if source.resolve(strict=True) != source or source.read_bytes() != b"first!":
            raise RuntimeError("Missing demo file")
        selected = []

        def observe(request):
            result = native(request)
            selected.append(result)
            return result

        controls.file_picker = SimpleNamespace(pick=observe)
        controls.exercise(None if attempts == 0 else source)
        (result,) = selected
        with (work / "native-results").open("a", encoding="ascii") as log:
            log.write("cancelled\n" if result is None else "selected\n")
        attempts += 1
        return result

    file_picker.pick = choose
