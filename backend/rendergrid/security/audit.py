"""Audit log writer. Always uses its own database session so a rolled-back request still
leaves its audit record, and never stores request bodies."""

import logging
import uuid

from rendergrid.db import SessionLocal
from rendergrid.models import AuditEvent

log = logging.getLogger("rendergrid.audit")


def record(action: str, outcome: str, *, user_id: uuid.UUID | None = None, username: str = "",
           target: str = "", status_code: int | None = None, ip: str = "", **detail) -> None:
    try:
        with SessionLocal() as db:
            db.add(AuditEvent(action=action[:96], outcome=outcome, user_id=user_id, username=username[:32],
                              target=target[:128], status_code=status_code, ip=ip[:64],
                              detail={k: v for k, v in detail.items() if v is not None}))
            db.commit()
    except Exception:  # auditing must never take the API down; the failure itself is logged
        log.exception("could not write audit event %s", action)
