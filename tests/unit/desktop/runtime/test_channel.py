"""Contract against the running protocol implementation, with no browser profile."""

import importlib.util
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from starlette.requests import Request

ROOT = Path(__file__).resolve().parents[4]
INSTALLER = ROOT / "deploy/installer"
ORIGIN = "http://127.0.0.1:45678"
NONCE = "19" * 16


def load(path):
    spec = importlib.util.spec_from_file_location("test_desktop_module", path)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


channel = load(INSTALLER / "desktop/channel.py")


def request(path, headers=(), method="POST"):
    return Request(
        dict(
            type="http",
            path=path,
            method=method,
            scheme="http",
            server=("127.0.0.1", 45678),
            headers=[(k.encode(), v.encode()) for k, v in headers],
        )
    )


@pytest.fixture
def state():
    return SimpleNamespace(origin=ORIGIN, stage="choose", desktop=channel.Channel("ef" * 16, 45678))


def open_challenge(state):
    result = state.desktop.guard(request("/_desktop/hello", [("x-scc-client", NONCE)]), state)
    data = json.loads(result.body)
    server = data["server"]
    record = state.desktop.record
    assert data == dict(v=1, server=server, proof=channel.proof(record, "server", NONCE, server))
    return [
        ("x-scc-client", NONCE),
        ("x-scc-server", server),
        ("x-scc-proof", channel.proof(record, "client", NONCE, server)),
    ]


def submit(state, headers):
    return state.desktop.guard(request("/_desktop/connect", headers), state).status_code


@pytest.mark.parametrize(
    "extra",
    [
        ("origin", ORIGIN),
        ("origin", "null"),
        ("cookie", "foreign=1"),
        ("sec-fetch-site", "same-origin"),
        ("x-scc-client", NONCE),
        ("content-length", "1"),
        ("transfer-encoding", "chunked"),
    ],
)
def test_browser_and_ambiguous_bootstrap_denied(state, extra):
    req = request("/_desktop/hello", [("x-scc-client", NONCE), extra])
    assert state.desktop.guard(req, state).status_code == 403
    assert not state.desktop.pending


def test_challenge_expires_and_is_single_use(monkeypatch, state):
    now = Mock(return_value=100)
    monkeypatch.setattr(channel, "time", SimpleNamespace(monotonic=now))
    original = open_challenge(state)
    now.return_value += channel.TTL
    assert submit(state, original) == 403
    fresh = open_challenge(state)
    assert submit(state, [*fresh[:-1], ("x-scc-proof", "ff" * 32)]) == 403
    assert submit(state, fresh) == 403
    assert state.desktop.window is None
    valid = open_challenge(state)
    assert submit(state, valid) == 204
    assert submit(state, valid) == 403


def test_replacement_drops_pending_requests_and_old_access(state):
    stale = open_challenge(state)
    for _ in range(channel.LIMIT):
        fresh = open_challenge(state)
    assert len(state.desktop.pending) == channel.LIMIT
    assert submit(state, stale) == 403
    assert submit(state, fresh) == 204
    before = ("cookie", "scc_window=" + state.desktop.window)
    for headers in (
        [before, before],
        [before, ("origin", "http://127.0.0.1:1")],
        [before, ("origin", ORIGIN), ("origin", ORIGIN)],
    ):
        assert state.desktop.guard(request("/", headers, "GET"), state).status_code == 403
    assert state.desktop.guard(request("/", [before], "GET"), state) is None
    assert state.desktop.guard(request("/", [before]), state).status_code == 403
    assert state.desktop.guard(request("/", [before, ("origin", ORIGIN)]), state) is None
    a, b = open_challenge(state), open_challenge(state)
    assert submit(state, a) == 204
    assert submit(state, b) == 403
    assert state.desktop.guard(request("/", [before], "GET"), state).status_code == 403


def test_descriptor_private_rotation_cleanup(tmp_path, state):
    def write(path, data):
        path.write_bytes(data)
        path.chmod(0o600)

    tmp_path.chmod(0o700)
    state.home, state.write = tmp_path, write
    path = tmp_path / "desktop.json"
    with channel.publish(state):
        raw = path.read_bytes()
        if os.name == "nt":
            assert b'"key"' not in raw
            raw = channel.protect_windows(raw, decrypt=True)
        record = json.loads(raw)
        assert record == state.desktop.record
        assert state.token == channel.MARKER
    assert not path.exists()
    with channel.publish(state):
        assert state.desktop.record["profile"] == record["profile"]
        assert state.desktop.record["generation"] != record["generation"]
        assert state.desktop.record["key"] != record["key"]
        write(path, b"changed")
    assert path.read_bytes() == b"changed"


def test_reject_arbitrary_profile_id(tmp_path):
    file = tmp_path / "desktop.id"
    file.write_text("../unsafe")
    file.chmod(0o600)
    with pytest.raises(ValueError):
        channel.profile_id(tmp_path, pytest.fail)


@pytest.mark.parametrize("isolated", [False, True])
@pytest.mark.parametrize("background", [False, True])
@pytest.mark.parametrize("trial", [None, "id"])
def test_restart_flags(monkeypatch, tmp_path, isolated, background, trial):
    monkeypatch.syspath_prepend(str(INSTALLER))
    update = load(INSTALLER / "update.py")
    run = Mock()
    monkeypatch.setattr(update, "subprocess", SimpleNamespace(Popen=run))
    monkeypatch.setattr(update, "read", lambda home: {})
    args = SimpleNamespace(
        entry=tmp_path,
        isolated_profile=tmp_path if isolated else None,
        desktop=True,
        background=background,
    )
    assert update.supervise(tmp_path, tmp_path, args, trial)
    command = run.call_args.args[0]
    assert command.count("--desktop") == 1
    assert ("--background" in command) is background
    assert ("--isolated-profile" in command) is isolated
    assert ("--trial" in command) == bool(trial)
