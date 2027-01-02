"""Measure Python allocations while verifying a signed lab package without applying it."""

import asyncio
import sys
import tempfile
import tracemalloc
from pathlib import Path

from starlette.datastructures import Headers


class LocalUpload:
    def __init__(self, path):
        self.path = path
        self.size = path.stat().st_size
        self.headers = Headers({"content-length": str(self.size)})

    async def stream(self):
        with self.path.open("rb") as source:
            while block := source.read(64 * 1024):
                yield block


def measure(kit, package):
    sys.path[:0] = [str(kit), str(kit / "library"), str(kit / "tls")]
    import update

    request = LocalUpload(package)
    with tempfile.TemporaryDirectory() as work:
        home = Path(work)
        tracemalloc.start()
        try:
            result = asyncio.run(update.receive_package(request, home, kit, None))
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        assert not list(home.iterdir())
    assert result["sequence"] > result["previous"]
    print("Signed bytes", request.size, "peak traced Python bytes", peak)
    print("Verified", result["previous"], "->", result["sequence"], result["build"])


if __name__ == "__main__":
    measure(*(Path(arg).resolve(strict=True) for arg in sys.argv[1:]))
