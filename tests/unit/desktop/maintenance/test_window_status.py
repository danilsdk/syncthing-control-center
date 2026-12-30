"""An internal readiness probe does not complete transfer, recovery or update."""

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from starlette.testclient import TestClient

DEPLOY = Path(__file__).resolve().parents[4] / "deploy"
sys.path[:0] = [str(DEPLOY / "installer"), str(DEPLOY / "compose/image")]
from desktop.channel import MARKER, Channel  # noqa: E402
from panel import create_panel  # noqa: E402

ORIGIN = "http://127.0.0.1:45678"


@pytest.fixture
def window():
    channel = Channel("ab" * 16, 45678)
    channel.window = "12" * 32
    state = SimpleNamespace(
        desktop=channel,
        token=MARKER,
        origin=ORIGIN,
        lifespan=None,
        observe=Mock(),
        role="center",
        stage="ready",
        failure=None,
        operation=None,
        isolated=True,
    )
    stop = Mock()
    with TestClient(
        create_panel(state, stop),
        base_url=ORIGIN,
        client=("127.0.0.1", 49000),
        headers={"X-SCC-Setup": MARKER, "Origin": ORIGIN},
        cookies={"scc_window": channel.window},
    ) as client:
        yield client, state, stop


@pytest.mark.parametrize(
    ("operation", "result"),
    [
        ("transferring", "received"),
        ("recovering", "restored"),
        ("updating", "updated"),
        ("updating", "rolled_back"),
    ],
)
def test_internal_ready_stays_in_wizard_until_receipt(window, operation, result):
    client, state, stop = window
    state.operation = operation
    assert client.get("/_desktop/context").json()["stage"] == operation
    status = client.get("/_desktop/status").json()
    assert status["stage"] == status["operation"] == operation
    wizard = client.get("/setup/state").json()
    assert wizard["stage"] == operation and "stop" not in wizard["actions"]
    assert client.post("/setup/stop").status_code == 409
    stop.assert_not_called()

    state.operation = result
    assert client.get("/_desktop/context").json()["stage"] == "ready"
    status = client.get("/_desktop/status").json()
    assert status["stage"] == "ready" and status["operation"] is None
    wizard = client.get("/setup/state").json()
    assert wizard["operation"] == result and "stop" in wizard["actions"]


@pytest.mark.parametrize("operation", ["interrupted", "something-new", "invalid_transfer"])
def test_unknown_or_inconsistent_result_cannot_unlock_ready_center(window, operation):
    client, state, stop = window
    state.operation = operation
    assert client.get("/_desktop/context").json()["stage"] == "unknown"
    assert client.get("/_desktop/status").json()["operation"] == "unknown"
    assert "stop" not in client.get("/setup/state").json()["actions"]
    assert client.post("/setup/stop").status_code == 409
    stop.assert_not_called()


def test_rejected_input_releases_clean_receiver_without_reporting_success(window):
    client, state, stop = window
    state.stage, state.role, state.operation = "choose", None, "invalid_transfer"
    assert client.get("/_desktop/context").json()["stage"] == "choose"
    assert client.get("/_desktop/status").json()["operation"] is None
    assert client.get("/setup/state").json()["operation"] == "invalid_transfer"
    assert client.post("/setup/stop").status_code == 204
    stop.assert_called_once_with()
