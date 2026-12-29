"""Executable examples for both native consumers of version one."""

import json
import re
from datetime import datetime
from pathlib import Path
from uuid import UUID

import pytest

DATA = Path(__file__).resolve().parents[3] / "docs/design/a/desktop-protocol/v1"
MESSAGES = json.loads((DATA / "messages.json").read_text("utf-8"))
FLOWS = json.loads((DATA / "flows.json").read_text("utf-8"))


def valid(message):
    if type(message.get("v")) is not int or message["v"] != 1:
        return False
    if not re.fullmatch("[0-9a-f]{32}", message.get("id", "")):
        return False
    rest = {k: v for k, v in message.items() if k not in ("v", "id", "action")}
    match message.get("action"):
        case "pick":
            return set(rest) == {"purpose"} and rest["purpose"] in (
                "folder",
                "exchange",
                "move",
                "update",
            )
        case "save":
            return set(rest) == {"purpose"} and rest["purpose"] in (
                "diagnostics",
                "exchange",
                "move",
            )
        case "package":
            return (
                set(rest) == {"platform", "release"}
                and rest["release"] == "stable"
                and (rest["platform"] in ("windows-x64", "macos-arm64"))
            )
        case "reveal":
            try:
                return set(rest) == {"copy"} and str(UUID(rest["copy"])) == rest["copy"]
            except ValueError:
                return False
        case "removal":
            return set(rest) == {"status"} and rest["status"] in (
                "removed",
                "retained",
                "residual",
                "unknown",
                "failed",
            )
        case "result":
            return set(rest) == {"status"} and rest["status"] in (
                "saved",
                "selected",
                "cancelled",
                "denied",
                "unsupported_version",
                "offline",
                "invalid_source",
                "invalid_digest",
                "invalid_signature",
            )
        case _:
            return False


@pytest.mark.parametrize("message", MESSAGES["allowed"])
def test_accept_intended_message_only(message):
    assert valid(message)
    for name in message:
        assert not valid({k: v for k, v in message.items() if k != name})
    for field in ("path", "url", "command", "token", "port", "script"):
        assert not valid({**message, field: "unexpected"})


@pytest.mark.parametrize("message", MESSAGES["denied"])
def test_invalid_message(message):
    assert not valid(message)


# Abstract observable states. Hiding keeps the previous state and its authority.
NEXT = {
    "start": {"connect"},
    "connect": {"trusted", "incompatible", "lost"},
    "incompatible": {"connect"},
    "lost": {"connect"},
    "trusted": {"login", "choose", "failed", "device", "rollback", "wizard"},
    "choose": {"center", "device"},
    "center": {"owner", "failed"},
    "owner": {"panel"},
    "device": {"invitation", "paired"},
    "invitation": {"paired"},
    "paired": {"offline"},
    "offline": {"paired"},
    "login": {"panel"},
    "panel": {"wizard", "login", "transfer", "updating"},
    "wizard": {"panel", "removing", "recovering"},
    "failed": {"recovering", "connect"},
    "updating": {"connect"},
    "recovering": {"connect"},
    "transfer": {"retired"},
    "retired": set(),
    "rollback": {"login"},
    "removing": {"result"},
    "result": set(),
}


def valid_flow(events):
    if not events or events[0] != "start":
        return False
    state = "start"
    hidden = False
    for event in events[1:]:
        if event == "hide" and state in ("panel", "paired") and not hidden:
            hidden = True
        elif event == "focus" and hidden:
            hidden = False
        elif hidden or state == "exit":
            return False
        elif event in NEXT[state] or event in ("exit", "lost"):
            state = event
        else:
            return False
    return True


@pytest.mark.parametrize("events", FLOWS["allowed"])
def test_transition_sequence(events):
    assert valid_flow(events)
    assert not valid_flow([e for e in events if e != "trusted"])
    assert not valid_flow([*events, "exit", "panel"])


@pytest.mark.parametrize("events", FLOWS["denied"])
def test_no_shortcut(events):
    assert not valid_flow(events)


def test_examples_cover_both_hosts_and_keep_separate_state():
    assert MESSAGES["v"] == FLOWS["v"] == 1
    assert {m["platform"] for m in MESSAGES["allowed"] if m["action"] == "package"} == {
        "windows-x64",
        "macos-arm64",
    }
    settings = FLOWS["preferences"]
    assert set(settings) == {"theme", "folders"}
    assert settings["theme"] in ("system", "light", "dark")
    assert all(str(UUID(k)) == k for k in settings["folders"])
    states = FLOWS["snapshots"]
    assert any(s["service"] == "ready" and s["link"] == "offline" for s in states)
    assert any(s["link"] == "online" and s["verification"] == "unknown" for s in states)
    assert {s["verification"] for s in states} == {"stale", "unknown", "verified"}
    for s in states:
        if s["verification"] == "unknown":
            assert s["checked"] is None
        else:
            assert datetime.fromisoformat(s["checked"]).utcoffset().total_seconds() == 0


@pytest.mark.parametrize("purpose", ["server", "client", "window"])
def test_handshake_vector(purpose):
    import hmac

    vector = json.loads((DATA / "handshake.json").read_text("utf-8"))
    fields = ("profile", "generation", "port", "client", "server")
    message = "|".join(["SCC", str(vector["v"]), purpose, *(str(vector[k]) for k in fields)])
    actual = hmac.digest(bytes(range(32)), message.encode("ascii"), "sha256").hex()
    assert vector["key"] == bytes(range(32)).hex()
    assert actual == vector[purpose + "_proof"]
