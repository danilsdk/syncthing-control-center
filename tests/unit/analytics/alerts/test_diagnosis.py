from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from app.analytics.alerts.diagnosis import diagnose, event_id

NOW = datetime(2026, 12, 21, 8, tzinfo=UTC)


@pytest.mark.parametrize(
    ("reason", "age", "due_in", "state"),
    [
        ("offline", 59, None, None),
        ("offline", 60, None, "delayed"),
        ("waiting", 30, 60, "at_risk"),
        ("waiting", 30, 61, None),
        ("paused", 30, 0, "delayed"),
        ("scheduled_pause", 28_800, None, "planned"),
        ("scheduled_pause", 28_800, -5, "at_risk"),
        ("unknown", 28_800, -5, "unknown"),
        ("evidence_unavailable", 28_800, -5, "unknown"),
    ],
)
def test_product_threshold_and_deadline(reason, age, due_in, state):
    outcome = diagnose(
        reason=reason,
        discovered_at=NOW - timedelta(seconds=age),
        deadline_at=NOW + timedelta(seconds=due_in) if due_in is not None else None,
        now=NOW,
        delay_seconds=60,
    )
    if state is None:
        assert outcome is None
    else:
        assert (outcome.state, outcome.reason, outcome.elapsed_seconds) == (
            state,
            reason,
            age,
        )


def test_lifecycle_identity_is_stable_and_bound_to_version_and_device():
    version = uuid4()
    identifier = event_id(version, "A")
    assert identifier == event_id(version, "A")
    assert identifier != event_id(version, "B")
    assert identifier != event_id(uuid4(), "A")
