"""Exercise local report export on a real kit using the isolated B25 fixture."""

import argparse
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "maintenance"))
from check_panel import browser, run, start_owner, with_folder


def check(package, profile):
    with_folder(package, profile)
    with run(package, profile) as (client, process):
        owner = start_owner(client, process)
        browser(Path(__file__).with_name("report.cjs"), profile, owner)
        assert not list((profile / "center-backups").glob("*.zip"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    with tempfile.TemporaryDirectory() as work:
        check(parser.parse_args().package.resolve(strict=True), Path(work) / "center")
