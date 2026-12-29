from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from app.analytics.alerts.devices import Evidence, evaluate
from app.analytics.alerts.service import Observation

NOW = datetime(2026, 12, 21, 8, tzinfo=UTC)
STALE = NOW - timedelta(seconds=45)


def member():
    return SimpleNamespace(
        id=uuid4(),
        node_id=uuid4(),
        confirmed_at=STALE,
        revoked_at=None,
        last_contact_at=NOW,
        last_observed_at=NOW,
        error=None,
        folders=[{"folder_id": "shared", "allow_files": True}],
        observation={
            "folders": [{"folder_id": "shared", "paused": False, "can_verify_files": True}]
        },
    )


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ("ok", Evidence(None)),
        ("offline", Evidence("offline")),
        ("source", Evidence("source_offline")),
        ("stale", Evidence("unknown")),
        ("access", Evidence("evidence_unavailable", "access")),
        ("revoked", Evidence("evidence_unavailable", "access")),
        ("new_agent", Evidence("waiting")),
        ("expired", Evidence("waiting")),
        ("mismatch", Evidence("waiting", "mismatch")),
        ("conflict", Evidence("waiting", "mismatch")),
        ("pending", Evidence("unknown", "changing")),
        ("missing", Evidence("unknown", "scan")),
        ("limit", Evidence("unknown", "scan")),
        ("paused", Evidence("paused")),
        ("scheduled", Evidence("scheduled_pause")),
    ],
)
def test_current_copy_needs_fresh_agent_scan_and_proof(case, expected):
    folder = SimpleNamespace(present=True, syncthing_folder_id="shared")
    version = SimpleNamespace(
        required_evidence="device_bytes",
        filename="demo.txt",
        size=5,
        sha256="test",
        discovered_at=STALE,
    )
    source, peer = member(), member()
    recipient = SimpleNamespace(
        bytes_result="match",
        bytes_checked_at=NOW,
        bytes_verified_at=NOW,
        bytes_agent_id=peer.id,
    )
    scan = SimpleNamespace(status="complete", observed_at=NOW, files={"demo.txt": [5, "test"]})
    scans = {peer.id: scan}
    planned = set()
    if case == "offline":
        peer.last_contact_at = STALE
    if case == "source":
        source.last_contact_at = STALE
        recipient.bytes_result = "unavailable"
    if case == "stale":
        peer.last_observed_at = STALE
    if case == "access":
        peer.folders = []
    if case == "revoked":
        peer.revoked_at = NOW
    if case == "new_agent":
        recipient.bytes_agent_id = uuid4()
    if case == "expired":
        recipient.bytes_checked_at = STALE
    if case == "mismatch":
        recipient.bytes_result = "mismatch"
    if case == "conflict":
        scan.files["demo.txt"] = [5, "other"]
    if case == "pending":
        scan.files["demo.txt"] = None
    if case == "missing":
        scans.clear()
    if case == "limit":
        scan.status = "limit"
    if case in {"paused", "scheduled"}:
        peer.observation["folders"][0]["paused"] = True
        recipient.bytes_result = "unavailable"
    if case == "scheduled":
        planned.add(peer.id)
    assert evaluate(version, recipient, folder, source, peer, scans, planned, NOW) == expected


def test_overdue_without_fresh_evidence_is_a_missed_goal_not_a_recovery():
    item = Observation(uuid4(), "peer", None, STALE, NOW, "unknown", overdue=True)
    result = item.assess(NOW, 900)
    assert (result.state, result.reason) == ("delayed", "unknown")
