"""Access checks and a structured audit with no user-provided text."""

from collections.abc import Iterator
from contextlib import contextmanager
from uuid import UUID

from sqlalchemy.orm import Session

from app.contracts.dto import User
from app.contracts.errors import AppError
from app.db import Database
from app.models import AccessAudit
from app.registry.permissions import Capability, account_for_access, has_access


def hidden_folder() -> AppError:
    return AppError(404, "not_found", "Folder was not found")


def audit(db, clock, actor_id, action, object_id, *, subject_id=None, result="succeeded"):
    db.add(
        AccessAudit(
            actor_id=actor_id,
            action=action,
            occurred_at=clock.now_utc(),
            object_id=object_id,
            subject_id=subject_id,
            result=result,
        )
    )


def record_failure(database, clock, actor_id, action, object_id, error, *, subject_id=None):
    with database.session() as db:
        audit(
            db,
            clock,
            actor_id,
            action,
            object_id,
            subject_id=subject_id,
            result="denied"
            if isinstance(error, AppError) and error.status_code in {403, 404}
            else "failed",
        )
        db.commit()


@contextmanager
def folder_operation(
    database: Database,
    clock,
    user: User,
    folder_id: UUID,
    action: str,
    *capabilities: Capability,
    operators_enabled: bool,
    external: bool = False,
) -> Iterator[Session]:
    """Hold an operator's authorization stable until a chunk or mutation finishes.

    External gateway operations have their own sessions. Administrator calls use
    their existing guard to leave even a pool of one connection available to A15.
    """
    try:
        with database.session() as db:
            if not (external and user.role == "administrator"):
                actor = account_for_access(db, user.id)
                if not has_access(
                    db, actor, folder_id, capabilities, operators_enabled=operators_enabled
                ):
                    raise hidden_folder()
            yield db
            audit(db, clock, user.id, action, folder_id)
            db.commit()
    except Exception as error:
        record_failure(database, clock, user.id, action, folder_id, error)
        raise
