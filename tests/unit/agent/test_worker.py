from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from app.agents import protocol as wire
from app.contracts.interfaces import AdapterError
from pydantic import ValidationError

from agent.center import CenterError
from agent.profile import Profile, load_profile, save_profile
from agent.worker import Worker

DEVICE = "-".join(["ABCDEFG"] * 8)


def profile():
    return Profile(
        agent_id=uuid4(),
        device_id=DEVICE,
        credential="x" * 43,
        center="https://scc.example",
        syncthing_url="http://127.0.0.1:8384",
        syncthing_key="test-key",
        watch=("watched",),
        allow_pause=("watched",),
    )


def test_local_profile_roundtrip_does_not_overwrite_existing_credentials(tmp_path):
    path = tmp_path / "agent" / "profile.json"
    original = profile()
    save_profile(path, original)
    with pytest.raises(FileExistsError):
        save_profile(path, profile())
    assert load_profile(path) == original


@pytest.mark.parametrize(
    "change",
    [
        {"center": "http://scc.example", "loopback_http": True},
        {"syncthing_url": "http://192.0.2.10:8384"},
        {"allow_pause": ("unregistered",)},
    ],
)
def test_profile_requires_local_syncthing_and_explicit_scope(change):
    original = profile()
    with pytest.raises(ValidationError):
        Profile.model_validate(original.model_dump() | change)


@pytest.mark.parametrize("asleep", [False, True])
def test_late_lease_does_not_touch_syncthing(asleep):
    center = Mock()
    center.start.return_value = wire.AgentLease(valid_seconds=2)
    adapter = Mock()
    elapsed = iter((0, 3))
    worker = Worker(
        profile(),
        center,
        adapter,
        ticks=(lambda: 0) if asleep else (lambda: next(elapsed)),
        wall_time=(lambda: next(elapsed)) if asleep else (lambda: 0),
    )
    receipt = worker._perform(SimpleNamespace(command_id=uuid4()))
    assert receipt.status == "rejected"
    assert not adapter.mock_calls


@pytest.mark.parametrize("behavior, expected", [("no_effect", "unknown"), ("timeout", "unknown")])
def test_patch_requires_observation_and_never_retries(behavior, expected):
    center = Mock()
    center.start.return_value = wire.AgentLease(valid_seconds=15)
    adapter = Mock()
    adapter.read_system.return_value = SimpleNamespace(device_id=DEVICE, source_session_id="one")
    adapter.read_folder.return_value = SimpleNamespace(paused=False)
    adapter.restart_required.return_value = False
    if behavior == "timeout":
        adapter.set_paused_guarded.side_effect = AdapterError("timeout", operation="write")
    worker = Worker(profile(), center, adapter, ticks=lambda: 0)
    command = SimpleNamespace(command_id=uuid4(), folder_id="watched", paused=True)
    assert worker._perform(command).status == expected
    assert adapter.set_paused_guarded.call_count == 1


def test_lost_start_response_does_not_send_a_patch():
    center = Mock()
    center.start.side_effect = CenterError()
    adapter = Mock()
    worker = Worker(profile(), center, adapter)
    with pytest.raises(CenterError):
        worker._perform(SimpleNamespace(command_id=uuid4()))
    assert not adapter.mock_calls


@pytest.mark.parametrize("restart", ["before", "after", None])
def test_pause_evidence_uses_the_observed_session(restart):
    center = Mock()
    center.start.return_value = wire.AgentLease(valid_seconds=15)
    adapter = Mock()
    epoch = "a" * 64
    old = SimpleNamespace(device_id=DEVICE, source_session_id=epoch)
    new = SimpleNamespace(device_id=DEVICE, source_session_id="b" * 64)
    adapter.read_system.side_effect = [
        new if restart == "before" else old,
        new if restart == "after" else old,
    ]
    adapter.read_folder.side_effect = [SimpleNamespace(paused=False), SimpleNamespace(paused=True)]
    adapter.restart_required.return_value = False
    command = SimpleNamespace(command_id=uuid4(), folder_id="watched", paused=True)
    receipt = Worker(profile(), center, adapter)._perform(command, epoch)
    assert receipt.status == {"before": "rejected", "after": "unknown", None: "applied"}[restart]
    assert receipt.source_session_id == (epoch if restart is None else None)
    assert adapter.set_paused_guarded.call_count == int(restart != "before")
