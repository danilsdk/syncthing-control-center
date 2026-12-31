"""Tests for the isolated Windows sampler. The cases below do not run SCC."""

import importlib.util
import json
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "measure", Path(__file__).with_name("measure_windows.py")
)
measure = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(measure)


def events():
    stages = (
        "window connected center managed owner panel devices maintenance-open minimized".split()
    )
    return "\n".join(f"{name} {t}ms" for t, name in enumerate(stages + ["activated"] * 20, start=1))


def processes():
    names = (
        "SCC.exe",
        "postgres.exe",
        "pythonw.exe",
        "msedgewebview2.exe",
        "syncthing.exe",
        "postgres.exe",
        "extra.exe",
    )
    return [
        {"ProcessId": i, "Name": name, "PrivateMemorySize64": 2, "WorkingSet64": 5}
        for i, name in enumerate(names, start=1)
    ]


def test_window_first_run_and_repeated_activation_are_distinct():
    samples = list(range(100, 120))
    assert measure.timings(events(), samples) == {
        "window_ms": 1,
        "panel_ms": 6,
        "reactivation_ms": samples,
    }


@pytest.mark.parametrize(
    "change",
    [
        lambda s: s.replace("panel", "wrong"),
        lambda s: s.replace("owner", "panel"),
        lambda s: s.replace("activated", "timeout", 1),
        lambda s: s.replace("panel 6", "panel 3"),
        lambda s: s + "\nactivated 44ms",
        lambda s: s + "\ninvalid",
    ],
)
def test_incomplete_or_contradictory_evidence_fails(change):
    with pytest.raises(RuntimeError):
        measure.timings(change(events()), [100] * 20)


def test_missing_duration_fails():
    with pytest.raises(RuntimeError):
        measure.timings(events(), [100] * 19)


def test_process_totals_do_not_disclose_identifiers_or_names():
    data = measure.memory(processes(), 1, 2)
    assert data["processes"] == 7
    assert data["working_set_sum"] == 35
    assert data["private_bytes"] == sum(data["private_by_component"].values()) == 14
    assert data["private_by_component"]["postgres"] == 4
    assert data["private_by_component"]["other"] == 2
    for private in (".exe", "ProcessId", "extra"):
        assert private not in json.dumps(data)


@pytest.mark.parametrize("index", range(5))
def test_no_success_with_missing_component(index):
    rows = processes()
    rows.pop(index)
    with pytest.raises(RuntimeError):
        measure.memory(rows, 1, 2)


def test_duplicate_process_and_unavailable_counter_fail():
    rows = processes()
    with pytest.raises(RuntimeError):
        measure.memory(rows + rows[:1], 1, 2)
    rows[-1]["PrivateMemorySize64"] = 0
    with pytest.raises(RuntimeError):
        measure.memory(rows, 1, 2)
