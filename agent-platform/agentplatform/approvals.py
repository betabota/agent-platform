"""Approval service (§6.2, §7.2, §11.4): G1–G4/GX, double confirmation for R4, single-use tokens."""
from __future__ import annotations

import hmac
import secrets
import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import audit, security
from .config import get_settings
from .enums import ApprovalStatus
from .errors import ApprovalError, Conflict, NotFound, PolicyViolation
from .models import Approval
from .util import as_utc, hash_obj, sha256_hex, utcnow


def request(
    s: Session, *, gate: str, subject: dict[str, Any], summary: str, requested_by: str,
    mission_id: uuid.UUID | None = None, task_id: uuid.UUID | None = None, risk: str | None = None,
    artifact_ids: list[str] | None = None, expires_hours: int | None = None,
) -> Approval:
    if risk == "R5":
        raise PolicyViolation("action R5 interdite : aucune approbation possible", code="forbidden_action")
    ap = Approval(
        gate=gate, risk=risk, requested_by=requested_by, subject=subject, subject_hash=hash_obj(subject),
        summary=summary, mission_id=mission_id, task_id=task_id, artifact_ids=[str(a) for a in artifact_ids or []],
        expires_at=utcnow() + timedelta(hours=expires_hours) if expires_hours else None,
    )
    s.add(ap)
    s.flush()
    audit.append(s, actor_id=requested_by, action="approval.requested", entity_type="approval", entity_id=ap.id,
                 mission_id=mission_id, after={"gate": gate, "risk": risk, "subject_hash": ap.subject_hash,
                                               "summary": summary})
    return ap


def get(s: Session, approval_id: uuid.UUID) -> Approval:
    ap = s.get(Approval, approval_id)
    if ap is None:
        raise NotFound("approbation introuvable")
    return ap


def needs_double_confirmation(ap: Approval) -> bool:
    return ap.risk == "R4"


def decide(s: Session, approval_id: uuid.UUID, *, decision: str, actor: str = "owner",
           comment: str | None = None) -> Approval:
    if actor != "owner":
        raise ApprovalError("seul le propriétaire peut décider d'une approbation")
    ap = get(s, approval_id)
    if ap.status != ApprovalStatus.PENDING.value:
        raise Conflict(f"approbation déjà {ap.status}")
    if ap.expires_at and as_utc(ap.expires_at) < utcnow():
        ap.status = ApprovalStatus.EXPIRED.value
        raise Conflict("approbation expirée")
    if decision not in ("approve", "reject"):
        raise ApprovalError("décision invalide (approve|reject)")
    ap.decided_by, ap.decision_comment = actor, comment
    if decision == "reject":
        ap.status, ap.decided_at = ApprovalStatus.REJECTED.value, utcnow()
    elif needs_double_confirmation(ap):
        if ap.first_approved_at is not None:
            raise Conflict("première approbation déjà donnée : confirmer via /confirm")
        ap.first_approved_at = utcnow()
    else:
        ap.status, ap.decided_at = ApprovalStatus.APPROVED.value, utcnow()
    audit.append(s, actor_id=actor, action=f"approval.{decision}", entity_type="approval", entity_id=ap.id,
                 mission_id=ap.mission_id, after={"status": ap.status, "comment": comment,
                                                  "awaiting_confirmation": ap.status == "pending"})
    return ap


def confirm(s: Session, approval_id: uuid.UUID, *, actor: str = "owner", subject_hash: str | None = None) -> Approval:
    if actor != "owner":
        raise ApprovalError("seul le propriétaire peut confirmer")
    ap = get(s, approval_id)
    if ap.status != ApprovalStatus.PENDING.value or ap.first_approved_at is None:
        raise Conflict("aucune première approbation en attente de confirmation")
    if subject_hash is not None and subject_hash != ap.subject_hash:
        raise ApprovalError("l'empreinte confirmée ne correspond pas au contenu approuvé")
    ap.status, ap.second_confirmation_at, ap.decided_at = ApprovalStatus.APPROVED.value, utcnow(), utcnow()
    audit.append(s, actor_id=actor, action="approval.confirmed", entity_type="approval", entity_id=ap.id,
                 mission_id=ap.mission_id, after={"status": ap.status})
    return ap


def _token_digest(token: str) -> str:
    key = get_settings().platform_secret or "dev-only-secret"
    return hmac.new(key.encode(), token.encode(), "sha256").hexdigest()


def issue_token(s: Session, ap: Approval) -> str:
    """Mint the single-use execution token. Only its HMAC is stored."""
    if ap.status != ApprovalStatus.APPROVED.value or ap.gate not in ("G3", "G4"):
        raise ApprovalError("jeton refusé : approbation G3/G4 non accordée")
    if ap.token_hash is not None:
        raise ApprovalError("jeton déjà émis pour cette approbation (usage unique)")
    token = secrets.token_urlsafe(32)
    ap.token_hash = _token_digest(token)
    ap.token_expires_at = utcnow() + timedelta(hours=get_settings().approval_token_ttl_hours)
    audit.append(s, actor_id="core", action="approval.token_issued", entity_type="approval", entity_id=ap.id,
                 mission_id=ap.mission_id, after={"expires_at": ap.token_expires_at.isoformat()})
    return token


def consume_token(s: Session, *, approval_id: uuid.UUID, token: str, subject: dict[str, Any], agent: str,
                  task_id: uuid.UUID | None = None) -> Approval:
    ap = get(s, approval_id)

    def fail(reason: str, severity: str = "high"):
        security.record_event(s, detected_by="approval_service", rule="token_rejected", severity=severity,
                              mission_id=ap.mission_id, task_id=task_id, agent=agent,
                              evidence={"approval_id": str(ap.id), "reason": reason})
        raise ApprovalError(f"jeton refusé : {reason}", code="token_rejected")

    if ap.status != ApprovalStatus.APPROVED.value:
        fail(f"approbation {ap.status}")
    if ap.token_hash is None:
        fail("aucun jeton émis")
    if ap.token_used_at is not None:
        fail("jeton déjà utilisé ou révoqué")
    if as_utc(ap.token_expires_at) < utcnow():
        fail("jeton expiré", "medium")
    if not hmac.compare_digest(ap.token_hash, _token_digest(token)):
        fail("jeton invalide")
    if hash_obj(subject) != ap.subject_hash:
        fail("le contenu à exécuter diffère du contenu approuvé (empreinte différente)", "critical")
    ap.token_used_at = utcnow()
    audit.append(s, actor_id=agent, action="approval.token_consumed", entity_type="approval", entity_id=ap.id,
                 mission_id=ap.mission_id)
    return ap


def expire_due(s: Session) -> list[Approval]:
    out = []
    now = utcnow()
    for ap in s.execute(select(Approval).where(Approval.status == ApprovalStatus.PENDING.value,
                                               Approval.expires_at.is_not(None))).scalars():
        if as_utc(ap.expires_at) < now:
            ap.status = ApprovalStatus.EXPIRED.value
            audit.append(s, actor_id="core", action="approval.expired", entity_type="approval", entity_id=ap.id,
                         mission_id=ap.mission_id)
            out.append(ap)
    return out


def digest_of_token(token: str) -> str:  # exposed for tests
    return sha256_hex(token)
