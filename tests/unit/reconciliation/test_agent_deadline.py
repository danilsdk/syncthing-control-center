"""Offers end before an obsolete local-time target could reach the device."""

from datetime import datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from app.reconciliation.agent_route import deadline


@pytest.mark.parametrize(
    ("instant", "paused", "seconds"),
    [
        ("2026-03-29T00:59:50Z", True, 10),  # Berlin jumps from 01:59 to 03:00
        ("2026-10-25T00:59:50Z", False, 10),  # 02:00 repeats
        ("2026-10-25T01:29:55Z", True, 5),  # second occurrence of 02:30
        ("2026-10-25T01:30:01Z", True, 0),  # target changed before dispatch
        ("2026-10-25T01:30:01Z", False, 30),
    ],
)
def test_rule_deadline(instant, paused, seconds):
    now = datetime.fromisoformat(instant)
    row = SimpleNamespace(
        source="rule",
        desired_paused=paused,
        rule_snapshot={
            "rule_id": str(uuid4()),
            "folder_id": str(uuid4()),
            "version": 1,
            "days_of_week": [7],
            "timezone": "Europe/Berlin",
            "start_time": "02:30",
            "end_time": "04:00",
            "enabled": True,
        },
    )
    assert deadline(row, now, None) == now + timedelta(seconds=seconds)


@pytest.mark.parametrize("seconds", [0, 3, 125])
def test_override_never_outlives_expiry_or_lease(seconds):
    now = datetime.fromisoformat("2026-10-25T00:59:50Z")
    expiry = now + timedelta(seconds=seconds)
    row = SimpleNamespace(source="manual")
    assert deadline(row, now, expiry) == now + timedelta(seconds=min(seconds, 30))
