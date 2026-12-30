"""Terminate only a spawned disposable writer at two real filesystem boundaries."""

import multiprocessing
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
sys.path[:0] = [str(ROOT / "deploy/installer"), str(ROOT / "backend"), str(ROOT)]
NAME = "demo.txt"
DATA = b"demo" * (512 * 1024)


def writer(directory, ready, resume, mid_write):
    from desktop import import_storage

    def pause():
        ready.set()
        if not resume.wait(40):
            raise TimeoutError

    if mid_write:
        original = os.fdopen

        def partial(fd, *args, **kwargs):
            stream = original(fd, *args, **kwargs)
            write = stream.write

            def split(data):
                length = write(data[:4096])
                stream.flush()
                os.fsync(fd)
                pause()
                return length + write(data[length:])

            stream.write = split
            return stream

        # Only this child splits the real write. The parent never patches its filesystem.
        os.fdopen = partial
    import_storage.publish(import_storage.Root(directory), NAME, DATA, pause)


def exercise(mid_write):
    context = multiprocessing.get_context("spawn")
    with tempfile.TemporaryDirectory() as temp:
        directory = Path(temp).resolve()
        ready, resume = context.Event(), context.Event()
        process = context.Process(target=writer, args=(directory, ready, resume, mid_write))
        process.start()
        try:
            assert ready.wait(30)
            (pending,) = directory.glob(".syncthing.*.tmp")
            assert pending.stat().st_size == (4096 if mid_write else len(DATA))
            assert not (directory / NAME).exists()
        finally:
            if process.is_alive():
                process.kill()
            process.join(15)
        assert process.exitcode not in (0, None)
        assert not (directory / NAME).exists()
        assert all(path == pending for path in directory.iterdir())
        from desktop import import_storage

        # A fresh user decision can publish complete bytes without taking an orphan's name.
        import_storage.publish(import_storage.Root(directory), NAME, DATA, lambda: None)
        assert (directory / NAME).read_bytes() == DATA
        print("Interrupted", "mid-write" if mid_write else "after fsync", "then published OK")


if __name__ == "__main__":
    for mode in (True, False):
        exercise(mode)
