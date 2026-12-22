"""Run A18's isolated acceptance on the existing Windows CI runner."""

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


if sys.platform == "win32" and os.environ.get("GITHUB_ACTIONS") == "true":

    def test_agent_with_native_windows_services():
        pg_bin = Path(
            os.environ.get("PGBIN")
            or Path(os.environ["ProgramFiles"]) / "PostgreSQL" / "17" / "bin"
        )
        assert (pg_bin / "initdb.exe").is_file(), "PostgreSQL 17 tools are required for Windows A18"
        result = subprocess.run(
            [
                sys.executable,
                "tests/integration/agent/check_live.py",
                "--bin-dir",
                str(pg_bin),
                "--install-service",
            ],
            cwd=ROOT,
            timeout=360,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        print(result.stdout)
