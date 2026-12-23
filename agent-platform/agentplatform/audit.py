from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from .models import AuditLog
from .util import canonical_json, jsonable, sha256_hex, utcnow


def _content(row: dict[str, Any]) -> str:
    return canonical_json({k: row[k] for k in sorted(row)})


def append(
    s: Session,
    *,
    actor_id: str,
    action: str,
    entity_type: str,
    entity_id: Any,
    mission_id: uuid.UUID | None = None,
    before: Any = None,
    after: Any = None,
    actor_type: str | None = None,
) -> AuditLog:
    if actor_type is None:
        actor_type = "owner" if actor_id == "owner" else ("system" if actor_id in ("core", "system") else "agent")
    if s.get_bind().dialect.name == "postgresql":
        s.execute(text("SELECT pg_advisory_xact_lock(424242)"))
    last = s.execute(select(AuditLog.hash).order_by(AuditLog.id.desc()).limit(1)).scalar_one_or_none()
    row = {
        "occurred_at": utcnow().isoformat(),
        "actor_type": actor_type,
        "actor_id": actor_id,
        "action": action,
        "entity_type": entity_type,
        "entity_id": str(entity_id),
        "mission_id": str(mission_id) if mission_id else None,
        "before": jsonable(before) if before is not None else None,
        "after": jsonable(after) if after is not None else None,
    }
    digest = sha256_hex((last or "") + _content(row))
    entry = AuditLog(
        occurred_at=utcnow().fromisoformat(row["occurred_at"]),
        actor_type=actor_type,
        actor_id=actor_id,
        action=action,
        entity_type=entity_type,
        entity_id=row["entity_id"],
        mission_id=mission_id,
        before=row["before"],
        after=row["after"],
        prev_hash=last,
        hash=digest,
    )
    s.add(entry)
    s.flush()
    return entry


def _row_of(e: AuditLog) -> dict[str, Any]:
    from .util import as_utc

    return {
        "occurred_at": as_utc(e.occurred_at).isoformat(),
        "actor_type": e.actor_type,
        "actor_id": e.actor_id,
        "action": e.action,
        "entity_type": e.entity_type,
        "entity_id": e.entity_id,
        "mission_id": str(e.mission_id) if e.mission_id else None,
        "before": e.before,
        "after": e.after,
    }


def verify(s: Session) -> dict[str, Any]:
    prev: str | None = None
    count = 0
    for e in s.execute(select(AuditLog).order_by(AuditLog.id)).scalars():
        count += 1
        expected = sha256_hex((prev or "") + _content(_row_of(e)))
        if e.prev_hash != prev or e.hash != expected:
            return {"ok": False, "checked": count, "first_invalid_id": e.id}
        prev = e.hash
    return {"ok": True, "checked": count, "first_invalid_id": None}
