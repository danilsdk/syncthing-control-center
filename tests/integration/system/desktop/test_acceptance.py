"""The evidence index must not turn a lab or a missing observation into a release."""

import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[4]
SPEC = importlib.util.spec_from_file_location(
    "acceptance", ROOT / "scripts/check_desktop_acceptance.py"
)
checks = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(checks)


def run(target="windows-x64", kind="installed-client"):
    return {
        "id": target,
        "target": target,
        "os": "Windows 11" if target == "windows-x64" else "macOS 26",
        "kind": kind,
        "sha256": "a" * 64,
        "artifact": "test.pkg",
        "commit": "b" * 40,
        "source": "https://github.com/danilsdk/syncthing-control-center/actions/runs/1/job/2",
        "results": {role: dict.fromkeys(checks.cases(role), "pass") for role in checks.ROLES},
    }


def test_live_index_has_matrix_for_each_kit():
    evidence = checks.read_report(checks.DEFAULT)
    assert {item["target"] for item in evidence} == set(checks.TARGETS)
    assert all(sum(1 for _ in checks.rows(item)) == 50 for item in evidence)
    for row in list(checks.matrix(evidence))[2:]:
        assert row.count("|") == 11


@pytest.mark.parametrize("kind", ["portable", "installer-image", "core-manifest", "installed-vm"])
def test_lab_and_vm_cannot_qualify_as_client(kind):
    assert not checks.covered([run(kind=kind), run("macos-arm64")])


def test_same_release_and_every_case_required_on_both_systems():
    mac = run("macos-arm64")
    assert checks.covered([run(), mac])
    mac["commit"] = "c" * 40
    assert not checks.covered([run(), mac])


@pytest.mark.parametrize("result", ["fail", "partial", "untested", None])
def test_gaps_and_failures_are_explicit(result):
    windows = run()
    if result:
        windows["results"]["device"]["startup"] = result
    else:
        del windows["results"]["device"]["startup"]
    assert ("device", "startup", result or "untested") in list(checks.rows(windows))
    assert not checks.covered([windows, run("macos-arm64")])


def test_one_off_transfer_does_not_confirm_a_synced_copy():
    item = run()
    item["results"]["device"] = {"file-transfer": "pass"}
    assert ("device", "copy", "untested") in list(checks.rows(item))
    assert ("device", "share", "untested") in list(checks.rows(item))
    assert not checks.covered([item, run("macos-arm64")])


def test_partial_results_cannot_be_combined():
    a, b = run(), run()
    a["results"]["center"] = {}
    b["results"]["device"] = {}
    assert not checks.covered([a, b, run("macos-arm64")])


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("sha256", "abc"),
        ("commit", "main"),
        ("os", "Windows Server 2025"),
        ("os", "Windows Server"),
        ("os", "Windows 11 arm64"),
        ("os", "Windows 11 x86"),
        ("os", "macOS 26"),
        ("target", "macos-intel"),
        ("source", "file:///tmp/log"),
        ("artifact", "home/user/downloads/SCC"),
        ("results", {"device": {}, "center": {"extra": "pass"}}),
        ("results", {"device": {"startup": "ok"}, "center": {}}),
        ("unknown", True),
    ],
)
def test_invalid_metadata(tmp_path, key, value):
    report = tmp_path / "report.json"
    report.write_text(json.dumps({"version": 1, "runs": [{**run(), key: value}]}))
    with pytest.raises(ValueError):
        checks.read_report(report)


@pytest.mark.parametrize("label", ["macOS 26 x64", "macOS 14 Intel", "macOS 13 x86_64"])
def test_intel_mac_cannot_supply_an_apple_silicon_result(tmp_path, label):
    p = tmp_path / "report.json"
    item = {**run("macos-arm64"), "os": label}
    p.write_text(json.dumps({"version": 1, "runs": [item]}))
    with pytest.raises(ValueError, match="OS does not match"):
        checks.read_report(p)


@pytest.mark.parametrize("label", ["Windows 11 x86_64", "Windows 11 x64", "Windows 11 Intel AMD64"])
def test_windows_x64_variants_are_recognized(label):
    assert checks.matches_platform({**run(), "os": label})


def test_duplicate_result_cannot_conceal_a_failure(tmp_path):
    p = tmp_path / "report.json"
    data = json.dumps({"version": 1, "runs": [run()]})
    p.write_text(data.replace('"offline": "pass"', '"offline": "fail", "offline": "pass"'))
    with pytest.raises(ValueError, match="Duplicate field"):
        checks.read_report(p)


def test_check_artifact_binds_both_name_and_bytes(tmp_path):
    p = tmp_path / "test.pkg"
    p.write_bytes(b"test")
    item = run()
    item["sha256"] = hashlib.sha256(b"test").hexdigest()
    assert checks.check_artifact(p, [item]) == ["windows-x64"]
    with pytest.raises(ValueError):
        checks.check_artifact(p, [{**item, "artifact": "other.pkg"}])
    p.write_bytes(b"changed")
    with pytest.raises(ValueError):
        checks.check_artifact(p, [item])


def report_data(path):
    html = path.read_text(encoding="utf-8")
    assert html.count('id="evidence">') == 1
    return json.loads(html.split('id="evidence">', 1)[1].split("</script>", 1)[0])


def test_html_has_both_roles_and_all_stages_without_combining_results(tmp_path):
    runs = checks.read_report(checks.DEFAULT)
    target = tmp_path / "report.html"
    checks.write_html(target, runs)
    data = report_data(target)
    assert data["runs"] == list(reversed(runs))
    assert data["covered"] == checks.covered(runs)
    for role, labels in data["cases"].items():
        assert dict(labels) == {case: checks.CASES[case] for case in checks.cases(role)}


def test_html_preserves_existing_file(tmp_path):
    target = tmp_path / "report.html"
    target.write_bytes(b"existing")
    with pytest.raises(FileExistsError):
        checks.write_html(target, [run()])
    assert target.read_bytes() == b"existing"


def test_html_treats_metadata_as_text(tmp_path):
    target = tmp_path / "report.html"
    sample = run()
    sample["artifact"] = "</script><script>unexpected()</script>"
    checks.write_html(target, [sample])
    assert sample["artifact"] not in target.read_text(encoding="utf-8")
    assert report_data(target)["runs"] == [sample]
