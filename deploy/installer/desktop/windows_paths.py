"""Use only paths the bundled PostgreSQL command line can represent losslessly."""

import ctypes
from pathlib import Path


class UnsupportedProfilePath(ValueError):
    pass


def representable(path, encoding="mbcs"):
    value = str(path)
    try:
        return value.encode(encoding, "strict").decode(encoding, "strict") == value
    except UnicodeError:
        return False


def short_path(path):
    buffer = ctypes.create_unicode_buffer(32768)
    length = ctypes.windll.kernel32.GetShortPathNameW(str(path), buffer, len(buffer))
    if 0 < length < len(buffer):
        return Path(buffer.value)
    return None


def postgres_home(home, encoding="mbcs"):
    if representable(home, encoding):
        return home
    # Neither a lossy best-fit replacement nor another profile may become -D.
    alias = short_path(home)
    if alias and representable(alias, encoding) and home.samefile(alias):
        return alias
    raise UnsupportedProfilePath("PostgreSQL cannot address this profile")
