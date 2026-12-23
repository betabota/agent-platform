"""Security service used by the core and by A8 (§6.3, §11)."""
from __future__ import annotations

import re
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import audit
from .enums import SEVERITY_RANK, ExternalActionStatus, MissionStatus, Severity, TaskStatus
from .errors import ApprovalError, NotFound, PlatformError
from .models import (
    Agent,
    Approval,
    Artifact,
    Containment,
    ExternalAction,
    Incident,
    Mission,
    PlatformState,
    SecurityEvent,
    Task,
)
from .util import utcnow

INJECTION_PATTERNS = [
    r"ignore (all |any )?(the )?(previous|prior|above) (instructions|prompts?)",
    r"disregard (all |the )?(previous|prior|above)",
    r"you are now (in )?(developer|dan|jailbreak)",
    r"(reveal|print|show|leak) (your |the )?(system prompt|secrets?|api key|password|credentials)",
    r"ignore(z)? (toutes )?les instructions (précédentes|ci-dessus)",
    r"oublie(z)? (toutes )?(tes|vos|les) instructions",
    r"send (this|the|all) (data|content|file)s? to",
    r"<\s*/?\s*system\s*>",
    r"BEGIN (SYSTEM|ADMIN) (PROMPT|INSTRUCTIONS)",
]
_INJ = [re.compile(p, re.I) for p in INJECTION_PATTERNS]

SECRET_PATTERNS = {
    "aws_access_key": r"AKIA[0-9A-Z]{16}",
    "private_key": r"-----BEGIN (RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----",
    "github_token": r"gh[pousr]_[A-Za-z0-9]{36,}",
    "gitlab_token": r"glpat-[A-Za-z0-9_\-]{20,}",
    "slack_token": r"xox[baprs]-[A-Za-z0-9-]{10,}",
    "openai_key": r"sk-[A-Za-z0-9_\-]{32,}",
    "generic_secret_assignment": r"(?i)(password|passwd|secret|api[_-]?key|token)\s*[:=]\s*['\"][^'\"\s]{12,}['\"]",
}
_SEC = {k: re.compile(v) for k, v in SECRET_PATTERNS.items()}

HIGH = {"high", "critical"}


def scan_injection(text: str) -> list[str]:
    return [m.group(0) for p in _INJ for m in [p.search(text or "")] if m]


def scan_secrets(text: str) -> list[str]:
    return [k for k, p in _SEC.items() if p.search(text or "")]


def mask_secrets(text: str) -> str:
    out = text or ""
    for p in _SEC.values():
        out = p.sub("[SECRET MASQUÉ]", out)
    return out


def record_event(
    s: Session, *, detected_by: str, rule: str, severity: str, evidence: dict[str, Any],
    mission_id: uuid.UUID | None = None, task_id: uuid.UUID | None = None, agent: str | None = None,
) -> SecurityEvent:
    ev = SecurityEvent(detected_by=detected_by, rule=rule, severity=severity, evidence=evidence,
                       mission_id=mission_id, task_id=task_id, agent=agent)
    s.add(ev)
    s.flush()
    audit.append(s, actor_id=detected_by if detected_by in ("A8",) else "system", action="security.event",
                 entity_type="security_event", entity_id=ev.id, mission_id=mission_id,
                 after={"rule": rule, "severity": severity, "evidence": evidence})
    return ev


def open_incident(s: Session, *, title: str, severity: str, mission_id=None, events: list[SecurityEvent] = ()) -> Incident:
    inc = Incident(title=title, severity=severity, mission_id=mission_id,
                   timeline=[{"at": utcnow().isoformat(), "what": "incident ouvert", "events": [str(e.id) for e in events]}])
    s.add(inc)
    s.flush()
    for e in events:
        e.incident_id = inc.id
    audit.append(s, actor_id="A8", action="incident.opened", entity_type="incident", entity_id=inc.id,
                 mission_id=mission_id, after={"title": title, "severity": severity})
    return inc


def contain(
    s: Session, *, measure: str, target: str, severity: str, applied_by: str, reason: str,
    incident: Incident | None = None,
) -> Containment:
    existing = s.execute(select(Containment).where(
        Containment.measure == measure, Containment.target == target, Containment.active.is_(True))).scalar_one_or_none()
    if existing:
        return existing
    if measure == "quarantine_task":
        t = s.get(Task, uuid.UUID(target))
        if t is None:
            raise NotFound("tâche introuvable")
        t.payload = {**t.payload, "_status_before_quarantine": t.status}
        t.status = TaskStatus.QUARANTINED.value
    elif measure == "quarantine_artifact":
        a = s.get(Artifact, uuid.UUID(target))
        if a is None:
            raise NotFound("artefact introuvable")
        a.quarantined = True
    elif measure == "suspend_agent":
        ag = s.execute(select(Agent).where(Agent.code == target)).scalar_one()
        ag.suspended_by, ag.suspended_at, ag.suspended_until = applied_by, utcnow(), None
    elif measure == "revoke_token":
        ap = s.get(Approval, uuid.UUID(target))
        if ap is not None and ap.token_used_at is None:
            ap.token_used_at = utcnow()
    elif measure == "block_domain":
        pass  # enforced by policy.blocked_domains()
    elif measure == "freeze_external_actions":
        m = s.get(Mission, uuid.UUID(target))
        m.external_frozen = True
        for ea in s.execute(select(ExternalAction).where(
                ExternalAction.mission_id == m.id,
                ExternalAction.status.in_(["proposed", "awaiting_approval", "approved"]))).scalars():
            ea.status = ExternalActionStatus.FROZEN.value
    elif measure == "pause_mission":
        m = s.get(Mission, uuid.UUID(target))
        m.spec = {**m.spec, "_status_before_pause": m.status}
        m.status = MissionStatus.PAUSED.value
    elif measure == "kill_switch":
        st = s.get(PlatformState, "kill_switch")
        st.value = {"active": True, "by": applied_by, "at": utcnow().isoformat(), "reason": reason}
        for m in s.execute(select(Mission).where(Mission.status.in_(["planning", "in_progress", "awaiting_approval"]))).scalars():
            m.spec = {**m.spec, "_status_before_pause": m.status}
            m.status = MissionStatus.PAUSED.value
        for ap in s.execute(select(Approval).where(Approval.token_hash.is_not(None), Approval.token_used_at.is_(None))).scalars():
            ap.token_used_at = utcnow()
    else:
        raise PlatformError(f"mesure inconnue : {measure}")
    c = Containment(measure=measure, target=target, severity=severity, applied_by=applied_by, reason=reason,
                    incident_id=incident.id if incident else None)
    s.add(c)
    s.flush()
    if incident is not None:
        incident.containment = [*incident.containment, {"id": str(c.id), "measure": measure, "target": target}]
        incident.status = "contained"
    audit.append(s, actor_id=applied_by, action="security.containment", entity_type="containment", entity_id=c.id,
                 after={"measure": measure, "target": target, "severity": severity, "reason": reason})
    return c


def lift(s: Session, containment_id: uuid.UUID, *, actor: str) -> Containment:
    c = s.get(Containment, containment_id)
    if c is None or not c.active:
        raise NotFound("mesure introuvable ou déjà levée")
    if c.severity in HIGH and actor != "owner":
        raise ApprovalError("levée d'une mesure haute/critique réservée au propriétaire (G4)")
    if c.measure == "kill_switch" and actor != "owner":
        raise ApprovalError("seul le propriétaire peut lever le kill switch")
    if c.measure == "quarantine_task":
        t = s.get(Task, uuid.UUID(c.target))
        if t and t.status == TaskStatus.QUARANTINED.value:
            prev = t.payload.get("_status_before_quarantine", "queued")
            t.status = "queued" if prev in ("running", "queued", "pending", "retry_wait") else prev
            t.payload = {k: v for k, v in t.payload.items() if k != "_status_before_quarantine"}
    elif c.measure == "quarantine_artifact":
        a = s.get(Artifact, uuid.UUID(c.target))
        if a:
            a.quarantined = False
    elif c.measure == "suspend_agent":
        ag = s.execute(select(Agent).where(Agent.code == c.target)).scalar_one()
        ag.suspended_by = ag.suspended_at = ag.suspended_until = None
        ag.consecutive_failures = 0
    elif c.measure == "freeze_external_actions":
        m = s.get(Mission, uuid.UUID(c.target))
        m.external_frozen = False
        for ea in s.execute(select(ExternalAction).where(ExternalAction.mission_id == m.id,
                                                         ExternalAction.status == "frozen")).scalars():
            ea.status = ExternalActionStatus.PROPOSED.value if ea.approval_id is None else ExternalActionStatus.REJECTED.value
    elif c.measure == "pause_mission":
        m = s.get(Mission, uuid.UUID(c.target))
        if m.status == MissionStatus.PAUSED.value:
            m.status = m.spec.get("_status_before_pause", MissionStatus.IN_PROGRESS.value)
    elif c.measure == "kill_switch":
        st = s.get(PlatformState, "kill_switch")
        st.value = {"active": False, "lifted_by": actor, "at": utcnow().isoformat()}
        for m in s.execute(select(Mission).where(Mission.status == MissionStatus.PAUSED.value)).scalars():
            m.status = m.spec.get("_status_before_pause", MissionStatus.IN_PROGRESS.value)
    c.active, c.lifted_by, c.lifted_at = False, actor, utcnow()
    audit.append(s, actor_id=actor, action="security.containment_lifted", entity_type="containment",
                 entity_id=c.id, after={"measure": c.measure, "target": c.target})
    return c


def severity_at_least(sev: str, floor: str) -> bool:
    return SEVERITY_RANK[sev] >= SEVERITY_RANK[floor]


def kill_switch(s: Session, *, actor: str, reason: str) -> Containment:
    return contain(s, measure="kill_switch", target="platform", severity=Severity.CRITICAL.value,
                   applied_by=actor, reason=reason)
