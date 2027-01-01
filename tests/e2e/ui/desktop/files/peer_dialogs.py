"""Drive both packaged Windows pickers on private desktops in a B32 test center."""

import os
import re
import runpy
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace


def install(kit, home, folder_driver):
    work = home.parent
    if (
        os.name != "nt"
        or home.name != "center"
        or work.parent != Path(tempfile.gettempdir()).resolve()
        or not re.fullmatch("scc-peer-test-[a-f0-9]{32}", work.name)
        or work.resolve(strict=True) != work
        or home.resolve(strict=True) != home
        or not (work / "native-picker").is_file()
    ):
        raise RuntimeError("Not a disposable desktop test")
    before = sys.path[:]
    try:
        sys.path[:0] = [str(kit), str(kit / "library"), str(kit / "tls")]
        import folder_choice
        from desktop import file_picker

        assert Path(file_picker.__file__).resolve() == kit / "library/desktop/file_picker.py"
        assert Path(folder_choice.__file__).resolve() == kit / "folder_choice.py"
        base = Path(__file__).resolve().parents[4] / "integration"
        exercise = runpy.run_path(str(base / "desktop/import/check_windows_picker.py"))["exercise"]
        choose = runpy.run_path(str(folder_driver))["choose"]
    finally:
        sys.path[:] = before

    native_file, regular = file_picker.pick, folder_choice.pick
    actions = []

    def record(action):
        actions.append(action)
        with (work / "native-results").open("a", encoding="ascii") as log:
            log.write(action + "\n")

    def send(state):
        if not state.isolated or state.home != home or actions:
            raise RuntimeError("Unexpected file selection")
        source = home / "import-demo/Пример.txt"
        if source.resolve(strict=True) != source:
            raise RuntimeError("Wrong demo file")
        selected = []

        def observe(request):
            result = native_file(request)
            selected.append(result)
            return result

        exercise.__globals__["file_picker"] = SimpleNamespace(pick=observe)
        exercise(source)
        (result,) = selected
        record("opened")
        return result

    def destination(state, *, save_copy=False):
        if not save_copy:
            return regular(state)
        if (
            not state.isolated
            or state.home != home
            or actions not in (["opened"], ["opened", "cancelled"])
        ):
            raise RuntimeError("Unexpected folder selection")
        target = home / "download-demo"
        if target.resolve(strict=True) != target:
            raise RuntimeError("Wrong demo directory")
        result = choose(folder_choice, None if len(actions) == 1 else target)
        if result is None:
            record("cancelled")
            return None
        record("selected")
        return folder_choice.checked_directory(state, result)

    file_picker.pick = send
    folder_choice.pick = destination
