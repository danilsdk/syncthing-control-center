"""Run the portable entry point after relocating an existing SCC login item."""

import plistlib
import sys
from pathlib import Path
from xml.parsers.expat import ExpatError

PORTABLE = Path(__file__).resolve().with_name("Portable")


def login_entry(root):
    return [
        str(root / "python/bin/python3.12"),
        "-I",
        "-B",
        "-S",
        str(root / "launcher.py"),
        "--background",
    ]


def relocate_login_item(file, payload, write_private):
    # Match the entire legacy plist before replacing it. The portable panel
    # will still refuse to overwrite unrelated files or symlinks.
    try:
        if file.is_symlink() or not file.is_file():
            return
        old = file.read_bytes()
        if old == payload:
            return
        arguments = plistlib.loads(old)["ProgramArguments"]
        previous = Path(arguments[4])
        if not previous.is_absolute() or previous.name != "launcher.py":
            return
        expected = plistlib.loads(payload)
        expected["ProgramArguments"] = login_entry(previous.parent)
        if old == plistlib.dumps(expected):
            write_private(file, payload)
    except (
        OSError,
        ValueError,
        TypeError,
        IndexError,
        KeyError,
        ExpatError,
        plistlib.InvalidFileException,
    ):
        # A denied or unrecognized entry must not keep the local wizard from opening.
        return


def main():
    sys.path.insert(0, str(PORTABLE))
    import launcher
    from local_stack import autostart, exclusive, private_home, write_private

    home = private_home()
    file, payload = autostart()
    try:
        if file.is_file() and home.is_dir():
            with exclusive(home) as acquired:
                if acquired:
                    relocate_login_item(file, payload, write_private)
    except OSError:
        # Startup registration is optional, even when macOS denies access to it.
        pass
    # Keep launch and role handling in the portable distribution.
    launcher.main()


if __name__ == "__main__":
    main()
