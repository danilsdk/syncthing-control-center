"""Only the local, current, authenticated window can consume a picker request."""

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from starlette.datastructures import Headers

ROOT = Path(__file__).resolve().parents[4] / "deploy/installer/desktop"


def module(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / f"{name}.py")
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


wizard = module("wizard")
preferences = module("preferences")


def request(*tokens):
    return SimpleNamespace(
        headers=Headers(raw=[(b"x-scc-picker", value.encode("ascii")) for value in tokens])
    )


@pytest.mark.parametrize("role", ["device", "center"])
def test_one_shot(role):
    window = SimpleNamespace(window="active", authorized=lambda _: True)
    target = object()
    owner = uuid4() if role == "center" else None
    data = {"agent" if owner else "operation": str(uuid4())}
    action = "start" if owner else "choose"
    picker = wizard.Picker()
    ticket = picker.request(window, request(), "picker", data, target, owner)
    assert ticket == {"id": ticket["id"], "v": 1, "action": "pick", "purpose": "folder"}
    with pytest.raises(ValueError):
        picker.request(window, request(ticket["id"], ticket["id"]), action, data, target, owner)
    reply = request(ticket["id"])
    picker.request(window, reply, action, data, target, owner)
    with pytest.raises(ValueError):
        picker.request(window, reply, action, data, target, owner)


@pytest.mark.parametrize(
    "change", ["target", "window", "owner", "agent", "control", "timeout", "replacement", "denied"]
)
def test_stale_picker(change, monkeypatch):
    window = SimpleNamespace(window="active", authorized=lambda _: True)
    data, target, owner = {"agent": str(uuid4())}, object(), uuid4()
    picker = wizard.Picker()
    ticket = picker.request(window, request(), "picker", data, target, owner)
    if change == "window":
        window.window = "changed"
    if change == "target":
        target = object()
    if change == "owner":
        owner = uuid4()
    if change == "agent":
        data["agent"] = str(uuid4())
    if change == "control":
        data["control"] = True
    if change == "timeout":
        now = wizard.monotonic()
        monkeypatch.setattr(wizard, "monotonic", lambda: now + 31)
    if change == "replacement":
        picker.request(window, request(), "picker", data, target, owner)
    if change == "denied":
        window.authorized = lambda _: False
    with pytest.raises(ValueError):
        picker.request(window, request(ticket["id"]), "start", data, target, owner)


def test_status_never_contains_state_details():
    state = SimpleNamespace(
        role="internal", stage="path", operation="secret", error="internal", token="sensitive"
    )
    assert wizard.status(state) == {
        "v": 1,
        "role": "unknown",
        "stage": "unknown",
        "operation": "unknown",
        "notification_owner": "core",
    }
    for op in wizard.OPERATIONS:
        state.operation = op
        assert wizard.status(state)["operation"] == op


@pytest.mark.parametrize(
    "raw",
    [
        b'{"theme":"blue"}',
        b'{"user":"a"}',
        b'{"folders":{"../":{}}}',
        b'{"theme":"dark","theme":"light"}',
        b'{"hintDismissed":1}',
        pytest.param(b" " * preferences.LIMIT + b"{}", id="too-large"),
    ],
)
def test_untrusted_preferences(raw):
    with pytest.raises(ValueError):
        preferences.normalized(raw)


def test_preferences_bound_to_account_and_profile(tmp_path):
    user = SimpleNamespace(id=uuid4())
    record = {"profile": uuid4().hex}
    state = SimpleNamespace(home=tmp_path, desktop=SimpleNamespace(record=record))
    original = preferences.filename(state, user)
    assert original != preferences.filename(state, SimpleNamespace(id=uuid4()))
    record["profile"] = uuid4().hex
    assert original != preferences.filename(state, user)
    assert json.loads(preferences.normalized(b"{}"))["folders"] == {}
    record["profile"] = "../"
    with pytest.raises(ValueError):
        preferences.filename(state, user)
