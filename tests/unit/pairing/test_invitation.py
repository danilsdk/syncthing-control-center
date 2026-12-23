"""The reservation is independent of networking, OS profiles and the wall clock."""

import importlib.util
from pathlib import Path

import pytest

MODULE = Path(__file__).resolve().parents[3] / "deploy/installer/invitation.py"
spec = importlib.util.spec_from_file_location("invitation", MODULE)
invite = importlib.util.module_from_spec(spec)
spec.loader.exec_module(invite)

PIN = "a" * 64
DEVICE = "1" * 64


def test_owner_approval_is_specific_to_the_device_and_certificate():
    window = invite.Invitation()
    window.open()
    tag = window.tag
    assert not window.propose(PIN, tag, DEVICE)
    assert not window.permits(tag, DEVICE)
    with pytest.raises(ValueError):
        window.approve(invite.comparison("b" * 64, tag, DEVICE))
    with pytest.raises(ValueError):
        window.propose(PIN, tag, "2" * 64)
    window.approve(invite.comparison(PIN, tag, DEVICE))
    assert window.propose(PIN, tag, DEVICE)
    assert window.permits(tag, DEVICE)
    assert not window.permits(tag, "3" * 64)
    window.cancel()
    assert not window.permits(tag, DEVICE)
    with pytest.raises(ValueError):
        window.propose(PIN, tag, DEVICE)


@pytest.mark.parametrize("clock", ["wall", "ticks"])
def test_expiry_including_sleep_or_clock_rollback(clock):
    now = {"wall": 1000, "ticks": 500}
    window = invite.Invitation(lambda: now["wall"], lambda: now["ticks"])
    window.open()
    tag = window.tag
    window.propose(PIN, tag, DEVICE)
    window.approve(window.proof)
    now[clock] += 299
    assert window.remaining() == 1
    now[clock] += 1
    assert not window.permits(tag, DEVICE)
    assert window.proof is None
    now[clock] -= 300
    with pytest.raises(ValueError):
        window.propose(PIN, tag, DEVICE)


def test_no_approval_for_unclaimed_or_previous_window():
    window = invite.Invitation()
    window.open()
    with pytest.raises(ValueError):
        window.approve(None)
    window.propose(PIN, window.tag, DEVICE)
    proof = window.proof
    window.cancel()
    window.open()
    window.propose(PIN, window.tag, "c" * 64)
    with pytest.raises(ValueError):
        window.approve(proof)
