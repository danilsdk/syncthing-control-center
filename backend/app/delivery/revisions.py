"""Evaluate original assignments independently of current policy and availability."""

from collections import defaultdict

from app.contracts.dto import DeliveryOriginalResult, DeliveryRevision, DeliverySummary
from app.models import DeliveryGoalRevision as Goal
from app.models import DeliveryRecipient as Recipient
from app.models import DeliveryVersion
from sqlalchemy import any_, case, func, select


def assign(db, row, devices, author_id, now, *, rule_revision=None):
    """The caller holds the version lock or has just inserted the version."""
    previous = None
    if rule_revision is None:
        previous = db.scalar(
            select(Goal).where(Goal.version_id == row.id).order_by(Goal.revision.desc()).limit(1)
        )
    ids = sorted(devices)
    if previous and (
        previous.required_device_ids == ids
        and previous.required_evidence == row.required_evidence
        and previous.deadline_at == row.deadline_at
    ):
        return
    timed = bool(ids) and row.deadline_at is not None
    original = timed and (
        previous is None
        or not db.scalar(select(Goal.revision).where(Goal.version_id == row.id, Goal.original))
    )
    db.add(
        Goal(
            version_id=row.id,
            revision=previous.revision + 1 if previous else 1,
            origin="rule" if rule_revision is not None else "manual",
            author_id=author_id,
            recorded_at=now,
            rule_revision=rule_revision,
            required_device_ids=ids,
            deadline_at=row.deadline_at,
            required_evidence=row.required_evidence,
            original=original,
        )
    )


def _result(now):
    # Both timestamps are first proofs retained on this version, including after
    # replacement. Neither latest availability nor later changes to required matter.
    first = case(
        (Goal.required_evidence == "device_bytes", Recipient.bytes_first_verified_at),
        else_=Recipient.confirmed_at,
    )
    proved = (
        select(func.count())
        .select_from(Recipient)
        .where(
            Recipient.version_id == Goal.version_id,
            Recipient.device_id == any_(Goal.required_device_ids),
            first <= Goal.deadline_at,
        )
        .correlate(Goal)
        .scalar_subquery()
    )
    return case(
        (~Goal.original, None),
        (Goal.origin == "legacy", "unknown"),
        (Goal.deadline_at > now, "pending"),
        (proved == func.cardinality(Goal.required_device_ids), "met"),
        else_="missed",
    )


def summary(db, where, now):
    """Use exactly the history's scope before applying the page limit."""
    result = _result(now).label("outcome")
    counts = dict(
        db.execute(
            select(result, func.count())
            .select_from(Goal)
            .join(DeliveryVersion, DeliveryVersion.id == Goal.version_id)
            .where(*where, Goal.original, Goal.deadline_at <= now)
            .group_by(result)
        ).all()
    )
    due = sum(counts.values())
    met = counts.get("met", 0)
    return DeliverySummary(
        due=due,
        met=met,
        missed=counts.get("missed", 0),
        unknown=counts.get("unknown", 0),
        on_time_ratio=met / due if due else None,
    )


def histories(db, versions, now):
    changes = defaultdict(list)
    original = {}
    if versions:
        query = (
            select(Goal, _result(now))
            .where(Goal.version_id.in_([v.id for v in versions]))
            .order_by(Goal.version_id, Goal.revision)
        )
        for goal, status in db.execute(query):
            changes[goal.version_id].append(
                DeliveryRevision.model_validate(goal, from_attributes=True)
            )
            if status is not None:
                original[goal.version_id] = DeliveryOriginalResult(
                    revision=goal.revision, deadline_at=goal.deadline_at, status=status
                )
    return {
        version.id: dict(
            policy_revisions=tuple(changes[version.id]),
            history_complete=not any(r.origin == "legacy" for r in changes[version.id]),
            original_result=original.get(version.id),
        )
        for version in versions
    }
