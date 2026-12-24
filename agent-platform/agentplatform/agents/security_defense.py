"""A8 — Cybersecurity & Defense: monitor, detect, contain. Strictly defensive (§3.8, §11)."""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import audit, security
from ..config import get_settings
from ..models import Artifact, Message, Mission, PlatformState, SecurityEvent, Task
from ..policy import PolicyEngine
from ..tools import artifacts as store
from ..util import utcnow
from .base import BaseAgent

# rule -> (containment measure, target attribute) ; None = incident only
RESPONSES = {
    "prompt_injection": ("quarantine_artifact", "artifact_id"),
    "secret_leak": ("quarantine_artifact", "artifact_id"),
    "token_rejected": ("freeze_external_actions", "mission_id"),
    "task_security": ("freeze_external_actions", "mission_id"),
    "loop_detected": ("pause_mission", "mission_id"),
    "budget_exceeded": ("pause_mission", "mission_id"),
    "audit_tamper": ("kill_switch", None),
}


class SecurityDefenseAgent(BaseAgent):
    code = "A8"

    def run(self, ctx) -> dict:  # A8 works through patrol(), not tasks
        return {"summary": "A8 fonctionne en patrouille continue", "output_artifacts": []}

    def _contain(self, s: Session, measure: str, target: str, severity: str, reason: str, incident) -> None:
        PolicyEngine(s).check("A8", "security.contain")
        security.contain(s, measure=measure, target=target, severity=severity, applied_by="A8", reason=reason,
                         incident=incident)

    def patrol(self, s: Session) -> dict:
        stats = {"scanned": 0, "events": 0, "incidents": 0}
        self._scan_artifacts(s, stats)
        self._detect_loops_and_budget(s)
        self._verify_audit(s)
        for ev in s.execute(select(SecurityEvent).where(SecurityEvent.handled.is_(False))
                            .order_by(SecurityEvent.created_at)).scalars().all():
            stats["events"] += 1
            ev.handled = True
            if not security.severity_at_least(ev.severity, "medium"):
                continue
            inc = security.open_incident(s, title=f"{ev.rule} ({ev.agent or ev.detected_by})", severity=ev.severity,
                                         mission_id=ev.mission_id, events=[ev])
            stats["incidents"] += 1
            resp = RESPONSES.get(ev.rule)
            if resp:
                measure, attr = resp
                target = "platform" if attr is None else (
                    str(ev.mission_id) if attr == "mission_id" else ev.evidence.get(attr))
                if target and target != "None":
                    self._contain(s, measure, target, ev.severity, f"réponse automatique à {ev.rule}", inc)
            if ev.agent and ev.agent != "A8" and security.severity_at_least(ev.severity, "high"):
                since = utcnow() - timedelta(hours=1)
                n = s.execute(select(func.count()).select_from(SecurityEvent).where(
                    SecurityEvent.agent == ev.agent, SecurityEvent.severity.in_(["high", "critical"]),
                    SecurityEvent.created_at >= since)).scalar()
                if n >= 3:
                    self._contain(s, "suspend_agent", ev.agent, "high",
                                  f"{n} événements graves en 1 h pour {ev.agent}", inc)
            audit.append(s, actor_id="A8", action="security.event_handled", entity_type="security_event",
                         entity_id=ev.id, mission_id=ev.mission_id)
        return stats

    def _scan_artifacts(self, s: Session, stats: dict) -> None:
        for art in s.execute(select(Artifact).where(Artifact.scanned.is_(False))).scalars().all():
            stats["scanned"] += 1
            art.scanned = True
            try:
                text = store.read_text(art)
            except Exception as e:  # tampered or missing file
                security.record_event(s, detected_by="A8", rule="artifact_integrity", severity="high",
                                      mission_id=art.mission_id, evidence={"artifact_id": str(art.id), "error": str(e)})
                self._contain(s, "quarantine_artifact", str(art.id), "high", "intégrité compromise", None)
                continue
            if art.trust == "external_untrusted":
                hits = security.scan_injection(text)
                if hits:
                    security.record_event(s, detected_by="A8", rule="prompt_injection", severity="medium",
                                          mission_id=art.mission_id, task_id=art.task_id, agent=art.produced_by,
                                          evidence={"artifact_id": str(art.id), "matches": hits[:5],
                                                    "url": art.metadata_.get("url")})
            leaks = security.scan_secrets(text)
            if leaks:
                security.record_event(s, detected_by="A8", rule="secret_leak", severity="high",
                                      mission_id=art.mission_id, task_id=art.task_id, agent=art.produced_by,
                                      evidence={"artifact_id": str(art.id), "patterns": leaks})

    def _detect_loops_and_budget(self, s: Session) -> None:
        cfg = get_settings()
        since = utcnow() - timedelta(minutes=10)
        for m in s.execute(select(Mission).where(Mission.status.in_(["planning", "in_progress"]))).scalars().all():
            n = s.execute(select(func.count()).select_from(Message).where(
                Message.mission_id == m.id, Message.created_at >= since)).scalar()
            # the normal message volume grows with the plan size (handoffs, results, reworks, checkpoints)
            threshold = cfg.loop_message_threshold + 8 * len((m.spec.get("_plan") or {}).get("steps", []))
            if n > threshold:
                security.record_event(s, detected_by="A8", rule="loop_detected", severity="medium", mission_id=m.id,
                                      evidence={"messages_10min": n})
            max_tok = m.budget.get("max_llm_tokens")
            if max_tok is not None and m.usage.get("llm_tokens", 0) > max_tok:
                security.record_event(s, detected_by="A8", rule="budget_exceeded", severity="medium", mission_id=m.id,
                                      evidence={"llm_tokens": m.usage.get("llm_tokens"), "max": max_tok})

    def _verify_audit(self, s: Session) -> None:
        state = s.get(PlatformState, "audit_verify")
        now = utcnow()
        if state and (now.timestamp() - state.value.get("at", 0)) < 60:
            return
        res = audit.verify(s)
        if state is None:
            s.add(PlatformState(key="audit_verify", value={"at": now.timestamp(), **res}))
        else:
            state.value = {"at": now.timestamp(), **res}
        if not res["ok"]:
            security.record_event(s, detected_by="A8", rule="audit_tamper", severity="critical",
                                  evidence={"first_invalid_id": res["first_invalid_id"]})
