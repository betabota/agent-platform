"""Orchestration engine (§4, §7, §12): missions, task DAG, gates G1–G4, retries, escalation."""
from __future__ import annotations

import random
import uuid
from datetime import timedelta
from typing import Any

from jsonschema import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import approvals, audit, security
from .config import get_settings
from .enums import AGENT_CODES, MAX_ATTEMPTS_BY_CLASS, ApprovalStatus, ExternalActionStatus, MissionStatus, TaskStatus
from .errors import Conflict, NotFound, PlatformError, PolicyViolation
from .models import Agent, Approval, Artifact, ExternalAction, Integration, Message, Mission, Task
from .policy import PolicyEngine, flow_allowed, kill_switch_active, validate_envelope
from .util import as_utc, hash_obj, utcnow

ACTIVE_MISSION = {MissionStatus.PLANNING.value, MissionStatus.IN_PROGRESS.value, MissionStatus.AWAITING_APPROVAL.value}
PRODUCER_KIND = {"A2": {"research"}, "A3": {"analysis"}, "A4": {"writing"}, "A5": {"validate"}, "A6": {"content"},
                 "A7": {"implement"}, "M1": {"checkpoint"}}
EXT_TERMINAL = {"succeeded", "failed", "rejected", "frozen"}
PRIORITY_RANK = {"critical": 0, "high": 1, "normal": 2, "low": 3}


# ---------------------------------------------------------------- messages
def record_message(
    s: Session, *, mtype: str, src: str, dst: str, mission_id: uuid.UUID, task: Task | None = None,
    payload: dict | None = None, trust: str = "internal", result: dict | None = None, error: dict | None = None,
    approval_id: uuid.UUID | None = None,
) -> Message | None:
    """Validate (schema + flow matrix) and persist a bus message. Returns None if the flow is blocked."""
    mid = uuid.uuid4()
    env: dict[str, Any] = {
        "schema_version": "2.0", "message_id": str(mid), "type": mtype, "mission_id": str(mission_id),
        "task_id": str(task.id) if task else None,
        "parent_task_id": str(task.parent_task_id) if task and task.parent_task_id else None,
        "from": src, "to": dst, "created_at": utcnow().isoformat(),
        "priority": task.priority if task else "normal",
        "attempt": task.attempt if task else 0, "max_attempts": task.max_attempts if task else 1,
        "timeout_s": task.timeout_s if task else 60,
        "idempotency_key": task.idempotency_key if task else None, "trust": trust,
        "approval_id": str(approval_id) if approval_id else None, "payload": payload or {},
    }
    if result is not None:
        env["result"] = result
    if error is not None:
        env["error"] = error
    try:
        validate_envelope(env)
    except ValidationError as e:
        raise PlatformError(f"message invalide : {e.message}", code="invalid_message") from e
    decision = "allowed" if flow_allowed(src, dst, mtype) else "blocked"
    s.add(Message(id=mid, mission_id=mission_id, task_id=task.id if task else None, type=mtype, from_actor=src,
                  to_actor=dst, trust=trust, envelope=env, policy_decision=decision))
    s.flush()
    if decision == "blocked":
        security.record_event(s, detected_by="policy_engine", rule="flow_blocked", severity="medium",
                              mission_id=mission_id, task_id=task.id if task else None,
                              agent=src if src in AGENT_CODES else None,
                              evidence={"from": src, "to": dst, "type": mtype, "message_id": str(mid)})
        return None
    return Message


# ---------------------------------------------------------------- missions
def _default_budget(spec: dict) -> dict:
    return {"max_web_requests": 50, "max_llm_tokens": 500_000, **(spec.get("budget") or {})}


def create_mission(s: Session, *, title: str, brief: str, spec: dict | None = None, owner: str = "owner") -> Mission:
    spec = dict(spec or {})
    if not title.strip() or not brief.strip():
        raise PlatformError("titre et brief obligatoires", code="invalid_mission")
    m = Mission(title=title, brief=brief, spec=spec, status=MissionStatus.PLANNING.value, stage="planning",
                budget=_default_budget(spec), usage={"web_requests": 0, "llm_tokens": 0, "auto_reworks": 0},
                created_by=owner, data_classification=spec.get("data_classification", "interne"))
    s.add(m)
    s.flush()
    audit.append(s, actor_id=owner, action="mission.created", entity_type="mission", entity_id=m.id,
                 mission_id=m.id, after={"title": title, "spec": spec})
    create_task(s, m, agent="M1", kind="plan", title="Plan de mission", payload={"brief": brief, "spec": spec},
                step_key="plan", idem=f"{m.id}:plan:0", priority="high")
    promote(s, m)
    return m


def get_mission(s: Session, mission_id: uuid.UUID) -> Mission:
    m = s.get(Mission, mission_id)
    if m is None:
        raise NotFound("mission introuvable")
    return m


def cancel_mission(s: Session, mission_id: uuid.UUID, actor: str = "owner") -> Mission:
    m = get_mission(s, mission_id)
    for t in s.execute(select(Task).where(Task.mission_id == m.id, Task.status.in_(
            ["pending", "queued", "retry_wait", "blocked", "escalated", "awaiting_approval"]))).scalars():
        t.status = TaskStatus.CANCELLED.value
    for ap in s.execute(select(Approval).where(Approval.mission_id == m.id,
                                               Approval.status == ApprovalStatus.PENDING.value)).scalars():
        ap.status, ap.decided_by, ap.decided_at = ApprovalStatus.CANCELLED.value, actor, utcnow()
    m.status = MissionStatus.CANCELLED.value
    audit.append(s, actor_id=actor, action="mission.cancelled", entity_type="mission", entity_id=m.id, mission_id=m.id)
    return m


def replan_mission(s: Session, mission_id: uuid.UUID, feedback: str, actor: str = "owner") -> Task:
    """Owner asks for a new plan mid-mission: stop pending work, keep history, M1 revises (new G1 required)."""
    m = get_mission(s, mission_id)
    if m.status in (MissionStatus.COMPLETED.value, MissionStatus.CANCELLED.value):
        raise Conflict(f"mission {m.status}")
    tasks = s.execute(select(Task).where(Task.mission_id == m.id)).scalars().all()
    if any(t.status == TaskStatus.RUNNING.value for t in tasks):
        raise Conflict("une tâche est en cours d'exécution : réessaie dans un instant")
    if s.execute(select(ExternalAction).where(ExternalAction.mission_id == m.id,
                                              ExternalAction.status.in_(["approved", "executing"]))).first():
        raise Conflict("une action externe approuvée est en cours : impossible de replanifier")
    for t in tasks:
        if t.status in ("pending", "queued", "retry_wait", "blocked", "escalated", "awaiting_approval"):
            t.status = TaskStatus.CANCELLED.value
    for ap in s.execute(select(Approval).where(Approval.mission_id == m.id,
                                               Approval.status == ApprovalStatus.PENDING.value)).scalars():
        ap.status, ap.decided_by, ap.decided_at = ApprovalStatus.CANCELLED.value, actor, utcnow()
    plan = m.spec.get("_plan", {})
    n = 1 + sum(t.kind == "plan" for t in tasks)
    history = [*m.spec.get("_feedback_history", []),
               {"round": n - 1, "comment": feedback, "origin": "replan", "rejected_plan_hash": None}]
    m.spec = {k: v for k, v in m.spec.items() if k != "_approved_deliverables"} | {"_feedback_history": history}
    m.external_read_scope = {}
    m.status, m.stage = MissionStatus.PLANNING.value, "planning"
    t = create_task(s, m, agent="M1", kind="plan", title=f"Plan de mission (révision {n - 1})",
                    payload={"brief": m.brief, "spec": {k: v for k, v in m.spec.items() if not k.startswith("_")},
                             "feedback_history": history, "previous_plan": plan},
                    step_key="plan", idem=f"{m.id}:plan:{n - 1}", priority="high")
    audit.append(s, actor_id=actor, action="mission.replan_requested", entity_type="mission", entity_id=m.id,
                 mission_id=m.id, after={"feedback": feedback})
    promote(s, m)
    return t


# ---------------------------------------------------------------- tasks
def create_task(
    s: Session, mission: Mission, *, agent: str, kind: str, title: str, payload: dict,
    depends_on: list[uuid.UUID] | None = None, step_key: str | None = None, parent: Task | None = None,
    approval_id: uuid.UUID | None = None, external_action_id: uuid.UUID | None = None, max_attempts: int = 3,
    rework_count: int = 0, idem: str | None = None, priority: str = "normal",
) -> Task:
    if idem:
        existing = s.execute(select(Task).where(Task.idempotency_key == idem)).scalar_one_or_none()
        if existing:
            return existing
    ag = s.execute(select(Agent).where(Agent.code == agent)).scalar_one_or_none()
    if ag is None:
        raise PlatformError(f"agent inconnu : {agent}")
    t = Task(mission_id=mission.id, assigned_agent=agent, kind=kind, title=title, payload=payload,
             depends_on=[str(d) for d in depends_on or []], step_key=step_key,
             parent_task_id=parent.id if parent else None, approval_id=approval_id,
             external_action_id=external_action_id, max_attempts=max_attempts, rework_count=rework_count,
             idempotency_key=idem, priority=priority, timeout_s=int(ag.definition.get("timeout_s", 1800)))
    s.add(t)
    s.flush()
    audit.append(s, actor_id="M1", action="task.created", entity_type="task", entity_id=t.id, mission_id=mission.id,
                 after={"agent": agent, "kind": kind, "step": step_key, "depends_on": t.depends_on})
    return t


def promote(s: Session, mission: Mission) -> list[Task]:
    """pending → queued when every dependency succeeded; hand off dependency outputs (§4.3 flow matrix)."""
    out = []
    pending = s.execute(select(Task).where(Task.mission_id == mission.id,
                                           Task.status == TaskStatus.PENDING.value)).scalars().all()
    for t in pending:
        deps = [s.get(Task, uuid.UUID(d)) for d in t.depends_on]
        if any(d is None or d.status != TaskStatus.SUCCEEDED.value for d in deps):
            continue
        inputs = []
        for d in deps:
            arts = (d.result or {}).get("output_artifacts", [])
            if d.assigned_agent != t.assigned_agent and d.assigned_agent != "M1":
                ok = record_message(s, mtype="task.handoff", src=d.assigned_agent, dst=t.assigned_agent,
                                    mission_id=mission.id, task=t, payload={"artifacts": arts, "from_step": d.step_key})
                if ok is None:
                    continue  # blocked flow: the artefacts are NOT handed over
            inputs.append({"step": d.step_key, "agent": d.assigned_agent, "kind": d.kind, "artifacts": arts,
                           "summary": (d.result or {}).get("summary", "")})
        t.payload = {**t.payload, "inputs": inputs}
        if t.assigned_agent != "M1":
            record_message(s, mtype="task.assign", src="M1", dst=t.assigned_agent, mission_id=mission.id, task=t,
                           payload={"kind": t.kind, "title": t.title}, approval_id=t.approval_id)
        t.status = TaskStatus.QUEUED.value
        out.append(t)
    return out


def claim(s: Session, agent_code: str) -> Task | None:
    if kill_switch_active(s):
        return None
    ag = s.execute(select(Agent).where(Agent.code == agent_code)).scalar_one()
    if not ag.enabled:
        return None
    if ag.suspended_at is not None:
        if ag.suspended_until is not None and as_utc(ag.suspended_until) <= utcnow() and ag.suspended_by == "circuit_breaker":
            ag.suspended_by = ag.suspended_at = ag.suspended_until = None
            ag.consecutive_failures = 0
        else:
            return None
    q = (select(Task).join(Mission, Mission.id == Task.mission_id)
         .where(Task.assigned_agent == agent_code, Task.status == TaskStatus.QUEUED.value,
                Mission.status.in_(ACTIVE_MISSION))
         .order_by(Task.created_at).limit(20))
    if s.get_bind().dialect.name == "postgresql":
        q = q.with_for_update(skip_locked=True, of=Task)
    rows = sorted(s.execute(q).scalars().all(), key=lambda t: PRIORITY_RANK.get(t.priority, 2))
    if not rows:
        return None
    t = rows[0]
    t.status, t.attempt, t.started_at = TaskStatus.RUNNING.value, t.attempt + 1, utcnow()
    t.lease_until = utcnow() + timedelta(seconds=t.timeout_s)
    audit.append(s, actor_id=agent_code, action="task.started", entity_type="task", entity_id=t.id,
                 mission_id=t.mission_id, after={"attempt": t.attempt})
    return t


def complete(s: Session, task: Task, result: dict) -> Task:
    if task.status != TaskStatus.RUNNING.value:
        raise Conflict(f"tâche {task.id} non en cours ({task.status})")
    task.status, task.result, task.error = TaskStatus.SUCCEEDED.value, result, None
    task.finished_at, task.lease_until = utcnow(), None
    ag = s.execute(select(Agent).where(Agent.code == task.assigned_agent)).scalar_one()
    ag.consecutive_failures = 0
    if task.assigned_agent != "M1":
        record_message(s, mtype="task.result", src=task.assigned_agent, dst="M1", mission_id=task.mission_id,
                       task=task, result={k: result[k] for k in ("status", "summary", "output_artifacts", "sources",
                                                                 "confidence") if k in result})
    audit.append(s, actor_id=task.assigned_agent, action="task.succeeded", entity_type="task", entity_id=task.id,
                 mission_id=task.mission_id, after={"summary": result.get("summary"),
                                                    "output_artifacts": result.get("output_artifacts", [])})
    mission = s.get(Mission, task.mission_id)
    _on_succeeded(s, mission, task)
    promote(s, mission)
    return task


def _backoff(attempt: int) -> float:
    cfg = get_settings()
    return min(cfg.retry_cap_s, cfg.retry_base_s * (2 ** max(0, attempt - 1))) * random.uniform(0.8, 1.2)


def fail(s: Session, task: Task, *, error_class: str, code: str, message: str, details: dict | None = None) -> Task:
    cfg = get_settings()
    err = {"class": error_class, "code": code, "message": message[:2000],
           "retryable": error_class in MAX_ATTEMPTS_BY_CLASS}
    task.error, task.lease_until = {**err, **({"details": details} if details else {})}, None
    src = task.assigned_agent
    if src != "M1":
        record_message(s, mtype="task.error", src=src, dst="M1", mission_id=task.mission_id, task=task, error=err)
    limit = min(task.max_attempts, MAX_ATTEMPTS_BY_CLASS.get(error_class, 1))
    if error_class in MAX_ATTEMPTS_BY_CLASS and task.attempt < limit:
        task.status = TaskStatus.RETRY_WAIT.value
        task.next_attempt_at = utcnow() + timedelta(seconds=_backoff(task.attempt))
        audit.append(s, actor_id=src, action="task.retry_scheduled", entity_type="task", entity_id=task.id,
                     mission_id=task.mission_id, after={**err, "next_attempt_at": task.next_attempt_at.isoformat()})
        return task
    if error_class in ("policy_violation", "security"):
        security.record_event(s, detected_by="policy_engine", rule=f"task_{error_class}", severity="high",
                              mission_id=task.mission_id, task_id=task.id, agent=src,
                              evidence={"code": code, "message": message[:500], **(details or {})})
    task.status, task.finished_at = TaskStatus.ESCALATED.value, utcnow()
    if error_class != "dependency":
        ag = s.execute(select(Agent).where(Agent.code == src)).scalar_one()
        ag.consecutive_failures += 1
        if ag.consecutive_failures >= cfg.circuit_breaker_failures and ag.suspended_at is None:
            ag.suspended_by, ag.suspended_at = "circuit_breaker", utcnow()
            ag.suspended_until = utcnow() + timedelta(seconds=cfg.circuit_breaker_pause_s)
            audit.append(s, actor_id="core", action="agent.circuit_open", entity_type="agent", entity_id=src,
                         after={"until": ag.suspended_until.isoformat()})
    audit.append(s, actor_id=src, action="task.escalated", entity_type="task", entity_id=task.id,
                 mission_id=task.mission_id, after=err)
    if task.kind == "execute_external" and task.external_action_id:
        ea = s.get(ExternalAction, task.external_action_id)
        if ea.status not in EXT_TERMINAL:
            ea.status, ea.error = ExternalActionStatus.FAILED.value, err
        _maybe_final_report(s, s.get(Mission, task.mission_id))
    return task


def block(s: Session, task: Task, question: str) -> Task:
    task.status, task.lease_until = TaskStatus.BLOCKED.value, None
    task.payload = {**task.payload, "question": question, "blocked_at": utcnow().isoformat()}
    if task.assigned_agent != "M1":
        record_message(s, mtype="task.question", src=task.assigned_agent, dst="M1", mission_id=task.mission_id,
                       task=task, payload={"question": question})
    audit.append(s, actor_id=task.assigned_agent, action="task.blocked", entity_type="task", entity_id=task.id,
                 mission_id=task.mission_id, after={"question": question})
    return task


def answer(s: Session, task_id: uuid.UUID, text: str, actor: str = "owner") -> Task:
    t = s.get(Task, task_id)
    if t is None:
        raise NotFound("tâche introuvable")
    if t.status != TaskStatus.BLOCKED.value:
        raise Conflict("la tâche n'attend pas de réponse")
    answers = [*t.payload.get("answers", []), {"question": t.payload.get("question"), "answer": text}]
    t.payload = {**{k: v for k, v in t.payload.items() if k not in ("question", "blocked_at")}, "answers": answers}
    t.status, t.attempt = TaskStatus.QUEUED.value, max(0, t.attempt - 1)
    audit.append(s, actor_id=actor, action="task.answered", entity_type="task", entity_id=t.id,
                 mission_id=t.mission_id, after={"answer": text})
    return t


def retry_task(s: Session, task_id: uuid.UUID, actor: str = "owner") -> Task:
    t = s.get(Task, task_id)
    if t is None:
        raise NotFound("tâche introuvable")
    if t.status not in (TaskStatus.ESCALATED.value, TaskStatus.FAILED.value):
        raise Conflict("seule une tâche escaladée/en échec peut être relancée")
    if t.kind == "execute_external":
        raise Conflict("une action externe échouée doit être reproposée et ré-approuvée (G3)")
    t.status, t.attempt, t.error, t.next_attempt_at = TaskStatus.QUEUED.value, 0, None, None
    audit.append(s, actor_id=actor, action="task.retried", entity_type="task", entity_id=t.id, mission_id=t.mission_id)
    return t


def cancel_task(s: Session, task_id: uuid.UUID, actor: str = "owner") -> Task:
    t = s.get(Task, task_id)
    if t is None:
        raise NotFound("tâche introuvable")
    if t.status in (TaskStatus.SUCCEEDED.value, TaskStatus.CANCELLED.value):
        raise Conflict(f"tâche déjà {t.status}")
    t.status = TaskStatus.CANCELLED.value
    if t.assigned_agent != "M1":
        record_message(s, mtype="task.cancel", src="M1", dst=t.assigned_agent, mission_id=t.mission_id, task=t)
    audit.append(s, actor_id=actor, action="task.cancelled", entity_type="task", entity_id=t.id, mission_id=t.mission_id)
    return t


def tick(s: Session) -> dict:
    """Periodic maintenance: retries due, expired leases, question timeouts, approval expiry, DAG promotion."""
    cfg, now, stats = get_settings(), utcnow(), {"requeued": 0, "lease_expired": 0, "question_timeout": 0}
    for t in s.execute(select(Task).where(Task.status == TaskStatus.RETRY_WAIT.value)).scalars():
        if t.next_attempt_at is None or as_utc(t.next_attempt_at) <= now:
            t.status, t.next_attempt_at = TaskStatus.QUEUED.value, None
            stats["requeued"] += 1
    for t in s.execute(select(Task).where(Task.status == TaskStatus.RUNNING.value)).scalars():
        if t.lease_until is not None and as_utc(t.lease_until) < now:
            stats["lease_expired"] += 1
            fail(s, t, error_class="timeout", code="lease_expired", message="délai d'exécution dépassé")
    for t in s.execute(select(Task).where(Task.status == TaskStatus.BLOCKED.value)).scalars():
        at = t.payload.get("blocked_at")
        if at and (now - as_utc(__import__("datetime").datetime.fromisoformat(at))).total_seconds() > cfg.question_timeout_hours * 3600:
            t.status = TaskStatus.ESCALATED.value
            stats["question_timeout"] += 1
            audit.append(s, actor_id="core", action="task.question_timeout", entity_type="task", entity_id=t.id,
                         mission_id=t.mission_id)
    approvals.expire_due(s)
    for m in s.execute(select(Mission).where(Mission.status.in_(ACTIVE_MISSION))).scalars():
        promote(s, m)
    return stats


# ---------------------------------------------------------------- plan & gates
def validate_plan(plan: dict) -> None:
    steps = plan.get("steps") or []
    if not steps:
        raise PlatformError("plan vide", code="invalid_plan")
    seen: dict[str, dict] = {}
    for st in steps:
        key, agent = st.get("key"), st.get("agent")
        if not key or key in seen:
            raise PlatformError(f"clé d'étape invalide ou dupliquée : {key}", code="invalid_plan")
        if agent not in PRODUCER_KIND:
            raise PlatformError(f"agent {agent} non planifiable dans une étape de production", code="invalid_plan")
        if st.get("kind") not in PRODUCER_KIND[agent]:
            raise PlatformError(f"type d'étape {st.get('kind')} incompatible avec {agent}", code="invalid_plan")
        for d in st.get("depends_on", []):
            if d not in seen:
                raise PlatformError(f"dépendance inconnue ou non ordonnée : {d}", code="invalid_plan")
            src = seen[d]["agent"]
            if src != agent and "M1" not in (src, agent) and not flow_allowed(src, agent, "task.handoff"):
                raise PlatformError(f"flux {src} → {agent} interdit par la matrice §4.3", code="invalid_plan")
        seen[key] = st
    producers = {k for k, st in seen.items() if st["agent"] in ("A4", "A6", "A7")}
    validated = {t for st in steps if st["agent"] == "A5" for t in st.get("payload", {}).get("targets", [])}
    if producers - validated:
        raise PlatformError(f"livrables non soumis à Validation : {sorted(producers - validated)}", code="invalid_plan")
    scope = plan.get("external_read_scope") or {}
    if not isinstance(scope.get("domains", []), list):
        raise PlatformError("périmètre de lecture invalide", code="invalid_plan")


def _on_succeeded(s: Session, m: Mission, t: Task) -> None:
    r = t.result or {}
    if t.kind == "plan":
        plan = r["plan"]
        validate_plan(plan)
        m.plan_artifact = uuid.UUID(r["output_artifacts"][0]) if r.get("output_artifacts") else None
        history = list(m.spec.get("_feedback_history", []))
        for a in t.payload.get("answers", []):  # owner answers to M1 questions are feedback for later revisions
            if a.get("answer") and all(h.get("comment") != a["answer"] for h in history):
                history.append({"round": None, "comment": a["answer"], "origin": "answer"})
        m.spec = {**m.spec, "_plan": plan, "_feedback_history": history}
        structural = {k: v for k, v in plan.items() if k not in ("revision", "profile")}
        subject = {"mission_id": str(m.id), "plan_hash": hash_obj(structural), "steps": plan["steps"],
                   "revision": plan.get("revision"),
                   "external_read_scope": plan.get("external_read_scope", {}),
                   "external_actions": plan.get("external_actions", [])}
        approvals.request(s, gate="G1", subject=subject, requested_by="M1", mission_id=m.id, task_id=t.id,
                          risk="R2" if plan.get("external_read_scope", {}).get("domains") else "R1",
                          summary=f"Plan de mission ({len(plan['steps'])} étapes) et périmètre de lecture externe",
                          artifact_ids=r.get("output_artifacts", []))
        record_message(s, mtype="approval.request", src="M1", dst="owner", mission_id=m.id, task=t,
                       payload={"gate": "G1"})
        m.status, m.stage = MissionStatus.AWAITING_APPROVAL.value, "G1"
    elif t.kind == "validate":
        verdict = r.get("verdict")
        targets = t.payload.get("targets", [])
        if verdict == "approved":
            _request_g2(s, m, t, targets)
        elif verdict == "changes_requested" and m.usage.get("auto_reworks", 0) < get_settings().max_rework_cycles:
            m.usage = {**m.usage, "auto_reworks": m.usage.get("auto_reworks", 0) + 1}
            _rework(s, m, targets, feedback=r.get("feedback", []), origin="A5")
        else:
            m.stage = "escalated"
            audit.append(s, actor_id="M1", action="mission.escalated", entity_type="mission", entity_id=m.id,
                         mission_id=m.id, after={"reason": f"validation : {verdict}", "feedback": r.get("feedback")})
            record_message(s, mtype="task.result", src="M1", dst="owner", mission_id=m.id, task=t,
                           payload={"escalation": "validation non concluante", "verdict": verdict})
    elif t.kind == "prepare_external_actions":
        ids = r.get("external_action_ids", [])
        for eid in ids:
            ea = s.get(ExternalAction, uuid.UUID(eid))
            _request_g3(s, m, ea, requested_by="M1", gate="G3", task=t)
        m.stage = "G3"
        if not ids:
            _maybe_final_report(s, m)
        else:
            m.status = MissionStatus.AWAITING_APPROVAL.value
    elif t.kind == "execute_external":
        ea = s.get(ExternalAction, t.external_action_id)
        ea.status, ea.receipt, ea.executed_at = ExternalActionStatus.SUCCEEDED.value, r.get("receipt"), utcnow()
        _maybe_final_report(s, m)
    elif t.kind == "final_report":
        m.status, m.stage, m.completed_at = MissionStatus.COMPLETED.value, "completed", utcnow()
        record_message(s, mtype="task.result", src="M1", dst="owner", mission_id=m.id, task=t,
                       result={"status": "succeeded", "summary": r.get("summary", ""),
                               "output_artifacts": r.get("output_artifacts", [])})
        audit.append(s, actor_id="M1", action="mission.completed", entity_type="mission", entity_id=m.id, mission_id=m.id)


def _latest_step_task(s: Session, m: Mission, key: str) -> Task | None:
    return s.execute(select(Task).where(Task.mission_id == m.id, Task.step_key == key)
                     .order_by(Task.created_at.desc()).limit(1)).scalar_one_or_none()


def _request_g2(s: Session, m: Mission, validation: Task, targets: list[str]) -> None:
    deliverables = []
    for key in targets:
        pt = _latest_step_task(s, m, key)
        for aid in (pt.result or {}).get("output_artifacts", []):
            a = s.get(Artifact, uuid.UUID(aid))
            deliverables.append({"artifact_id": aid, "name": a.name, "kind": a.kind, "version": a.version,
                                 "sha256": a.sha256})
    report = (validation.result or {}).get("output_artifacts", [])
    subject = {"mission_id": str(m.id), "deliverables": deliverables, "validation_report": report, "targets": targets}
    approvals.request(s, gate="G2", subject=subject, requested_by="M1", mission_id=m.id, task_id=validation.id,
                      risk="R1", summary=f"Livrables validés par A5 ({len(deliverables)})",
                      artifact_ids=[d["artifact_id"] for d in deliverables] + report)
    record_message(s, mtype="approval.request", src="M1", dst="owner", mission_id=m.id, task=validation,
                   payload={"gate": "G2"})
    m.status, m.stage = MissionStatus.AWAITING_APPROVAL.value, "G2"


def _rework(s: Session, m: Mission, targets: list[str], *, feedback: Any, origin: str) -> None:
    plan = m.spec.get("_plan", {})
    steps = {st["key"]: st for st in plan.get("steps", [])}
    n = 1 + max((t.rework_count for t in s.execute(select(Task).where(Task.mission_id == m.id)).scalars()), default=0)
    new_ids: dict[str, uuid.UUID] = {}
    for key in targets:
        prev = _latest_step_task(s, m, key)
        deps = [(_latest_step_task(s, m, d).id) for d in steps.get(key, {}).get("depends_on", [])]
        nt = create_task(s, m, agent=prev.assigned_agent, kind=prev.kind, title=f"{prev.title} (révision {n})",
                         payload={**{k: v for k, v in prev.payload.items() if k != "inputs"}, "feedback": feedback,
                                  "feedback_from": origin, "previous_artifacts": (prev.result or {}).get("output_artifacts", [])},
                         depends_on=deps, step_key=key, rework_count=n, idem=f"{m.id}:{_round(m)}:{key}:r{n}")
        new_ids[key] = nt.id
    vkey = next((k for k, st in steps.items() if st["agent"] == "A5"), "validation")
    create_task(s, m, agent="A5", kind="validate", title=f"Validation (révision {n})",
                payload={"targets": targets, "criteria": steps.get(vkey, {}).get("payload", {}).get("criteria", {})},
                depends_on=list(new_ids.values()), step_key=vkey, rework_count=n, idem=f"{m.id}:{_round(m)}:{vkey}:r{n}")
    m.status, m.stage = MissionStatus.IN_PROGRESS.value, "production"
    audit.append(s, actor_id="M1", action="mission.rework", entity_type="mission", entity_id=m.id, mission_id=m.id,
                 after={"cycle": n, "origin": origin, "targets": targets})


def _round(m: Mission) -> str:
    n = m.spec.get("_plan_round", 0)
    return f"p{n}" if n else "p"


def materialize_plan(s: Session, m: Mission, plan: dict) -> list[Task]:
    keys: dict[str, uuid.UUID] = {}
    out = []
    for st in plan["steps"]:
        t = create_task(s, m, agent=st["agent"], kind=st["kind"], title=st.get("title", st["key"]),
                        payload=st.get("payload", {}), depends_on=[keys[d] for d in st.get("depends_on", [])],
                        step_key=st["key"], idem=f"{m.id}:{_round(m)}:{st['key']}:r0")
        keys[st["key"]] = t.id
        out.append(t)
    return out


def propose_external_action(s: Session, m: Mission, *, integration: str, action: str, params: dict,
                            proposed_by: str) -> ExternalAction:
    PolicyEngine(s).check(proposed_by, "external.propose", mission=m)
    integ = s.execute(select(Integration).where(Integration.code == integration)).scalar_one_or_none()
    if integ is None:
        raise PlatformError(f"intégration inconnue : {integration}", code="unknown_integration")
    spec = next((a for a in integ.actions if a["name"] == action), None)
    if spec is None:
        raise PlatformError(f"action {action} non déclarée pour {integration}", code="unknown_action")
    missing = [k for k in spec.get("input_schema", {}).get("required", []) if k not in params]
    if missing:
        raise PlatformError(f"paramètres manquants : {missing}", code="invalid_params")
    request = {"integration": integration, "action": action, "params": params}
    ea = ExternalAction(mission_id=m.id, integration=integration, action=action, risk=spec["risk"], request=request,
                        request_hash=hash_obj(request))
    s.add(ea)
    s.flush()
    audit.append(s, actor_id=proposed_by, action="external_action.proposed", entity_type="external_action",
                 entity_id=ea.id, mission_id=m.id, after={**request, "risk": ea.risk, "hash": ea.request_hash})
    return ea


def external_subject(ea: ExternalAction) -> dict:
    return {"external_action_id": str(ea.id), "request": ea.request, "request_hash": hash_obj(ea.request),
            "risk": ea.risk}


def _request_g3(s: Session, m: Mission, ea: ExternalAction, *, requested_by: str, gate: str, task: Task | None) -> Approval:
    integ = s.execute(select(Integration).where(Integration.code == ea.integration)).scalar_one()
    ap = approvals.request(s, gate=gate, subject=external_subject(ea), requested_by=requested_by, mission_id=m.id,
                           task_id=task.id if task else None, risk=ea.risk,
                           summary=f"{integ.name} · {ea.action} ({ea.risk}"
                                   f"{', irréversible/publique : double confirmation' if ea.risk == 'R4' else ''})")
    ea.approval_id, ea.status = ap.id, ExternalActionStatus.AWAITING_APPROVAL.value
    record_message(s, mtype="approval.request", src=requested_by, dst="owner" if requested_by == "M1" else "owner",
                   mission_id=m.id, task=task, payload={"gate": gate, "external_action_id": str(ea.id)})
    return ap


def request_incident_response(s: Session, m: Mission, ea: ExternalAction) -> Approval:
    """A8 proposes an external defensive response (e.g. alert webhook) → G4."""
    return _request_g3(s, m, ea, requested_by="A8", gate="G4", task=None)


def _maybe_final_report(s: Session, m: Mission) -> None:
    if m.stage not in ("G3",):
        return
    eas = s.execute(select(ExternalAction).where(ExternalAction.mission_id == m.id)).scalars().all()
    if any(ea.status not in EXT_TERMINAL for ea in eas):
        return
    m.status, m.stage = MissionStatus.IN_PROGRESS.value, "reporting"
    create_task(s, m, agent="M1", kind="final_report", title="Rapport final de mission", payload={},
                idem=f"{m.id}:{_round(m)}:final_report", priority="high")


def decide(s: Session, approval_id: uuid.UUID, *, decision: str, comment: str | None = None,
           actor: str = "owner") -> Approval:
    ap = approvals.decide(s, approval_id, decision=decision, actor=actor, comment=comment)
    if ap.status != ApprovalStatus.PENDING.value:
        _dispatch(s, ap)
    return ap


def confirm(s: Session, approval_id: uuid.UUID, *, actor: str = "owner", subject_hash: str | None = None) -> Approval:
    ap = approvals.confirm(s, approval_id, actor=actor, subject_hash=subject_hash)
    _dispatch(s, ap)
    return ap


def _dispatch(s: Session, ap: Approval) -> None:
    m = s.get(Mission, ap.mission_id) if ap.mission_id else None
    approved = ap.status == ApprovalStatus.APPROVED.value
    if m is not None:
        record_message(s, mtype="approval.decided", src="core", dst="A8" if ap.requested_by == "A8" else "M1",
                       mission_id=m.id, approval_id=ap.id, payload={"gate": ap.gate, "status": ap.status,
                                                                    "comment": ap.decision_comment})
    if ap.gate == "GX":
        _dispatch_platform_change(s, ap, approved)
        return
    if m is None or m.status == MissionStatus.CANCELLED.value:
        return
    if ap.gate == "G1":
        plan = m.spec.get("_plan", {})
        if approved:
            scope = plan.get("external_read_scope", {})
            m.external_read_scope = {**scope, "approved": True, "approval_id": str(ap.id)}
            m.budget = {**m.budget, "max_web_requests": scope.get("max_requests", m.budget.get("max_web_requests", 50))}
            m.status, m.stage = MissionStatus.IN_PROGRESS.value, "production"
            m.spec = {**m.spec, "_plan_round": m.spec.get("_plan_round", 0) + 1}  # replans never reuse earlier tasks
            materialize_plan(s, m, plan)
            promote(s, m)
        else:
            n = 1 + len(s.execute(select(Task).where(Task.mission_id == m.id, Task.kind == "plan")).scalars().all())
            history = [*m.spec.get("_feedback_history", []),
                       {"round": n - 1, "comment": ap.decision_comment or "", "approval_id": str(ap.id),
                        "rejected_plan_hash": (ap.subject or {}).get("plan_hash")}]
            m.spec = {**m.spec, "_feedback_history": history}
            m.status, m.stage = MissionStatus.PLANNING.value, "planning"
            create_task(s, m, agent="M1", kind="plan", title=f"Plan de mission (révision {n - 1})",
                        payload={"brief": m.brief, "spec": {k: v for k, v in m.spec.items() if not k.startswith("_")},
                                 "feedback_history": history, "previous_plan": plan},
                        step_key="plan", idem=f"{m.id}:plan:{n - 1}", priority="high")
            promote(s, m)
    elif ap.gate == "G2":
        if approved:
            plan = m.spec.get("_plan", {})
            m.status = MissionStatus.IN_PROGRESS.value
            m.spec = {**m.spec, "_approved_deliverables": ap.subject.get("deliverables", [])}
            if plan.get("external_actions"):
                m.stage = "preparing_external"
                create_task(s, m, agent="M1", kind="prepare_external_actions",
                            title="Préparer les actions externes", payload={"actions": plan["external_actions"]},
                            idem=f"{m.id}:{_round(m)}:prepare_external", priority="high")
            else:
                m.stage = "G3"
                _maybe_final_report(s, m)
            promote(s, m)
        else:
            _rework(s, m, ap.subject.get("targets", []), feedback=[ap.decision_comment or "Rejeté par le propriétaire"],
                    origin="owner")
            promote(s, m)
    elif ap.gate in ("G3", "G4"):
        ea = s.execute(select(ExternalAction).where(ExternalAction.approval_id == ap.id)).scalar_one_or_none()
        if ea is None:
            return
        if approved:
            if m.external_frozen or ea.status == ExternalActionStatus.FROZEN.value:
                raise PolicyViolation("actions externes gelées par A8 sur cette mission", code="frozen")
            ea.status = ExternalActionStatus.APPROVED.value
            create_task(s, m, agent="A7", kind="execute_external", title=f"Exécuter {ea.integration}.{ea.action}",
                        payload={"external_action_id": str(ea.id)}, approval_id=ap.id, external_action_id=ea.id,
                        max_attempts=3 if ea.risk == "R3" else 1, idem=f"{m.id}:exec:{ea.id}", priority="high")
            if m.status == MissionStatus.AWAITING_APPROVAL.value:
                m.status = MissionStatus.IN_PROGRESS.value
            promote(s, m)
        else:
            ea.status = ExternalActionStatus.REJECTED.value
            _maybe_final_report(s, m)
            promote(s, m)


def review_integration(integ: Integration) -> list[str]:
    """A8 automated security review attached to every GX request (§13)."""
    findings = []
    for a in integ.actions:
        if a.get("risk") not in ("R2", "R3", "R4"):
            findings.append(f"action {a.get('name')} : niveau de risque {a.get('risk')} non autorisé pour une intégration")
    if integ.secret_ref and not integ.secret_ref.startswith("env:"):
        findings.append("secret_ref doit référencer un coffre (env:NOM), jamais une valeur")
    for d in integ.egress_domains:
        if "*" in d.strip("*.") or d.strip() in ("*", ""):
            findings.append(f"domaine de sortie trop large : {d}")
    return findings


def request_integration_enable(s: Session, code: str, actor: str = "owner") -> Approval:
    integ = s.execute(select(Integration).where(Integration.code == code)).scalar_one_or_none()
    if integ is None:
        raise NotFound("intégration introuvable")
    if integ.enabled:
        raise Conflict("intégration déjà active")
    findings = review_integration(integ)
    subject = {"type": "integration.enable", "code": code, "version": integ.version, "actions": integ.actions,
               "egress_domains": integ.egress_domains, "config": integ.config, "a8_review": findings}
    return approvals.request(s, gate="GX", subject=subject, requested_by=actor, risk="R1",
                             summary=f"Activer l'intégration {integ.name} — revue A8 : "
                                     f"{'OK' if not findings else str(len(findings)) + ' problème(s)'}")


def _dispatch_platform_change(s: Session, ap: Approval, approved: bool) -> None:
    subj = ap.subject
    if not approved or subj.get("type") != "integration.enable":
        return
    integ = s.execute(select(Integration).where(Integration.code == subj["code"])).scalar_one()
    if hash_obj({"actions": integ.actions, "egress": integ.egress_domains, "config": integ.config}) != hash_obj(
            {"actions": subj["actions"], "egress": subj["egress_domains"], "config": subj["config"]}):
        raise PolicyViolation("l'intégration a changé depuis la demande d'approbation", code="subject_changed")
    if subj.get("a8_review"):
        raise PolicyViolation("revue A8 non conforme : corriger l'intégration avant activation", code="a8_review_failed")
    integ.enabled, integ.approved_by = True, ap.decided_by
    audit.append(s, actor_id="owner", action="integration.enabled", entity_type="integration", entity_id=integ.code,
                 after={"approval_id": str(ap.id)})
