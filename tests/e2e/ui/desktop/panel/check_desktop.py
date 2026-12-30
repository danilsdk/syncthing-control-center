"""Use the two-profile A44 fixture with the real local UI and owner and observer."""

import argparse
import json
import subprocess
import sys
from pathlib import Path


def inspect(client, owner, reader, theme):
    payload = dict(
        origin=client.origin,
        window=client.cookies["scc_window"],
        owner=owner,
        reader=reader,
        theme=theme,
    )
    subprocess.run(
        ["node", Path(__file__).with_name("desktop.cjs")],
        input=json.dumps(payload).encode(),
        timeout=110,
        check=True,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kit", type=Path)
    sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "integration/desktop/wizard"))
    from check_wizard import check

    check(parser.parse_args().kit.resolve(strict=True), inspect)
