"""Classify persisted A16 evidence without treating missing data as a delivery outcome."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID, uuid5

Reason = Literal[
    "offline",
    "source_offline",
    "paused",
    "scheduled_pause",
    "waiting",
    "unknown",
    "evidence_unavailable",
]
State = Literal["delayed", "at_risk", "planned", "unknown"]
_EVENT_NAMESPACE = UUID("f0ee6bbf-6ffe-4f4d-b833-ecb982bc8ecb")


@dataclass(frozen=True)
class Diagnosis:
    reason: Reason
    state: State
    elapsed_seconds: int


def event_id(version_id: UUID, device_id: str) -> UUID:
    return uuid5(_EVENT_NAMESPACE, f"{version_id}/{device_id}")


def diagnose(
    *,
    reason: Reason,
    discovered_at: datetime,
    deadline_at: datetime | None,
    now: datetime,
    delay_seconds: int,
) -> Diagnosis | None:
    elapsed = max(0, int((now - discovered_at).total_seconds()))
    deadline_due = deadline_at is not None and deadline_at <= now
    deadline_near = deadline_at is not None and deadline_at <= now + timedelta(
        seconds=delay_seconds
    )
    if reason in {"unknown", "evidence_unavailable"}:
        state = "unknown"
    elif reason == "scheduled_pause":
        state = "at_risk" if deadline_near else "planned"
    elif elapsed >= delay_seconds or deadline_due:
        state = "delayed"
    elif deadline_near:
        state = "at_risk"
    else:
        return None
    return Diagnosis(reason, state, elapsed)
