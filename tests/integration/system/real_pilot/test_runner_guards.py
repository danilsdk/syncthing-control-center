"""Verify A14's success criteria and process ownership when pytest times out."""

import importlib.util
import os
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[4]


@pytest.fixture
def runner():
    spec = importlib.util.spec_from_file_location(
        "a14_runner", ROOT / "scripts/check_real_pilot.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    "testcases",
    [
        "",
        '<testcase name="model"/>',
        '<testcase name="model"/><testcase name="native"><skipped/></testcase>',
        '<testcase name="model"/><testcase name="native"><failure/></testcase>',
    ],
)
def test_incomplete_pilot_report_is_rejected(runner, tmp_path, testcases):
    report = tmp_path / "report.xml"
    report.write_text(
        f"<testsuites><testsuite>{testcases}</testsuite></testsuites>",
        encoding="utf-8",
    )
    with pytest.raises(RuntimeError, match="every requested scenario"):
        runner.verify_results(report, ["model.py::model", "native.py::native"])


def test_complete_pilot_report_is_accepted(runner, tmp_path):
    report = tmp_path / "report.xml"
    report.write_text(
        '<testsuites><testsuite><testcase name="model"/><testcase name="native"/>'
        "</testsuite></testsuites>",
        encoding="utf-8",
    )
    runner.verify_results(report, ["model.py::model", "native.py::native"])


def install_bench(monkeypatch, *, running):
    events = []
    locked = False
    active = running

    @contextmanager
    def operation_lock():
        nonlocal locked
        locked = True
        try:
            yield
        finally:
            locked = False

    def start():
        nonlocal active
        assert locked
        active = True
        events.append("start")

    def stop():
        nonlocal active
        assert locked
        active = False
        events.append("stop")
        return {"running": []}

    monkeypatch.setitem(
        sys.modules,
        "bench",
        SimpleNamespace(
            operation_lock=operation_lock,
            read_state=lambda: {"nodes": [object()]},
            owned=lambda _: active,
            start=start,
            stop=stop,
        ),
    )
    return events


def test_parent_cleans_up_its_bench_after_child_timeout(runner, tmp_path, monkeypatch):
    events = install_bench(monkeypatch, running=False)
    with pytest.raises(subprocess.TimeoutExpired):
        with runner.native_bench(tmp_path) as service:
            runner.run(
                [sys.executable, "-c", "import time; time.sleep(10)"],
                os.environ.copy(),
                timeout=0.1,
                service_bench=service,
            )
    assert events == ["start", "stop"]


def test_parent_leaves_an_existing_bench_running(runner, tmp_path, monkeypatch):
    events = install_bench(monkeypatch, running=True)
    with pytest.raises(RuntimeError, match="existing Syncthing bench"):
        with runner.native_bench(tmp_path):
            pytest.fail("A14 acquired an existing bench")
    assert events == []
