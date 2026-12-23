"""REST API /api/v1 (§9) + minimal owner web UI."""
from __future__ import annotations

import hmac
import uuid
from pathlib import Path
from typing import Any, Iterator

from fastapi import Depends, FastAPI, Form, Header, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import audit, db, orchestrator, runtime, security, seed
from ..config import get_settings
from ..errors import NotFound, PlatformError
from ..models import (Agent, AgentPolicy, Approval, Artifact, AuditLog, Containment, ExternalAction, Incident,
                      Integration, Mission, PlatformState, SecurityEvent, Task)
from ..policy import kill_switch_active
from ..tools import artifacts as store
from ..util import jsonable

templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))


def row(o: Any, *fields: str) -> dict:
    return {f: jsonable(getattr(o, f)) for f in fields}


MISSION_F = ("id", "title", "brief", "status", "stage", "external_read_scope", "external_frozen", "budget", "usage",
             "created_at", "completed_at")
TASK_F = ("id", "mission_id", "assigned_agent", "kind", "step_key", "title", "status", "priority", "attempt",
          "max_attempts", "rework_count", "depends_on", "result", "error", "approval_id", "created_at", "finished_at")
APPROVAL_F = ("id", "mission_id", "gate", "risk", "requested_by", "summary", "subject", "subject_hash", "artifact_ids",
              "status", "decided_by", "decision_comment", "first_approved_at", "second_confirmation_at",
              "requested_at", "decided_at")
ART_F = ("id", "mission_id", "task_id", "produced_by", "kind", "name", "version", "sha256", "size_bytes", "mime_type",
         "trust", "quarantined", "scanned", "created_at")


def get_session() -> Iterator[Session]:
    with db.session_scope() as s:
        yield s


def owner(request: Request, authorization: str | None = Header(default=None)) -> str:
    expected = get_settings().owner_token
    supplied = ""
    if authorization and authorization.lower().startswith("bearer "):
        supplied = authorization[7:]
    elif request.cookies.get("ap_owner"):
        supplied = request.cookies["ap_owner"]
    if not expected or not supplied or not hmac.compare_digest(supplied, expected):
        raise HTTPException(401, "authentification propriétaire requise")
    return "owner"


class MissionIn(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    brief: str = Field(min_length=1)
    spec: dict = Field(default_factory=dict)


class DecisionIn(BaseModel):
    decision: str
    comment: str | None = None


class ConfirmIn(BaseModel):
    subject_hash: str | None = None


class AnswerIn(BaseModel):
    answer: str


class KillSwitchIn(BaseModel):
    active: bool
    reason: str = ""


class IntegrationIn(BaseModel):
    code: str
    name: str
    kind: str
    actions: list[dict]
    config: dict = Field(default_factory=dict)
    egress_domains: list[str] = Field(default_factory=list)
    secret_ref: str | None = None


def create_app(init: bool = True) -> FastAPI:
    cfg = get_settings()
    if init:
        db.configure(cfg.database_url)
        db.init_db()
        with db.session_scope() as s:
            seed.seed(s)
    app = FastAPI(title="Agent Platform", version="0.1.0")

    @app.exception_handler(PlatformError)
    async def _platform_error(_: Request, e: PlatformError):
        return JSONResponse({"error": e.code, "message": e.message}, status_code=e.status_code)

    api = "/api/v1"
    O = Depends(owner)
    S = Depends(get_session)

    @app.get(f"{api}/health")
    def health(s: Session = S):
        return {"status": "ok", "kill_switch": kill_switch_active(s)}

    # ---- missions
    @app.post(f"{api}/missions", status_code=201)
    def create_mission(body: MissionIn, s: Session = S, _: str = O):
        m = orchestrator.create_mission(s, title=body.title, brief=body.brief, spec=body.spec)
        return row(m, *MISSION_F)

    @app.get(f"{api}/missions")
    def list_missions(s: Session = S, _: str = O):
        return [row(m, *MISSION_F) for m in s.execute(select(Mission).order_by(Mission.created_at.desc())).scalars()]

    @app.get(f"{api}/missions/{{mid}}")
    def get_mission(mid: uuid.UUID, s: Session = S, _: str = O):
        m = orchestrator.get_mission(s, mid)
        return {**row(m, *MISSION_F),
                "tasks": [row(t, *TASK_F) for t in s.execute(select(Task).where(Task.mission_id == mid)
                                                               .order_by(Task.created_at)).scalars()],
                "approvals": [row(a, *APPROVAL_F) for a in s.execute(select(Approval).where(Approval.mission_id == mid)
                                                                      .order_by(Approval.requested_at)).scalars()],
                "artifacts": [row(a, *ART_F) for a in s.execute(select(Artifact).where(Artifact.mission_id == mid)
                                                                 .order_by(Artifact.created_at)).scalars()],
                "external_actions": [row(e, "id", "integration", "action", "risk", "request", "request_hash", "status",
                                         "receipt", "error", "approval_id")
                                     for e in s.execute(select(ExternalAction).where(ExternalAction.mission_id == mid)).scalars()]}

    @app.post(f"{api}/missions/{{mid}}/cancel")
    def cancel_mission(mid: uuid.UUID, s: Session = S, _: str = O):
        return row(orchestrator.cancel_mission(s, mid), *MISSION_F)

    @app.post(f"{api}/missions/{{mid}}/pause")
    def pause_mission(mid: uuid.UUID, s: Session = S, _: str = O):
        orchestrator.get_mission(s, mid)
        c = security.contain(s, measure="pause_mission", target=str(mid), severity="low", applied_by="owner",
                             reason="pause demandée par le propriétaire")
        return row(c, "id", "measure", "target", "active")

    @app.post(f"{api}/missions/{{mid}}/resume")
    def resume_mission(mid: uuid.UUID, s: Session = S, _: str = O):
        cs = s.execute(select(Containment).where(Containment.measure == "pause_mission", Containment.target == str(mid),
                                                 Containment.active.is_(True))).scalars().all()
        if not cs:
            raise NotFound("aucune pause active")
        for c in cs:
            security.lift(s, c.id, actor="owner")
        return row(orchestrator.get_mission(s, mid), *MISSION_F)

    @app.get(f"{api}/missions/{{mid}}/audit")
    def mission_audit(mid: uuid.UUID, s: Session = S, _: str = O):
        return [row(e, "id", "occurred_at", "actor_id", "action", "entity_type", "entity_id", "after", "hash")
                for e in s.execute(select(AuditLog).where(AuditLog.mission_id == mid).order_by(AuditLog.id)).scalars()]

    # ---- tasks
    def _task(s: Session, tid: uuid.UUID) -> Task:
        t = s.get(Task, tid)
        if t is None:
            raise NotFound("tâche introuvable")
        return t

    @app.get(f"{api}/tasks/{{tid}}")
    def get_task(tid: uuid.UUID, s: Session = S, _: str = O):
        return {**row(_task(s, tid), *TASK_F), "payload": jsonable(_task(s, tid).payload)}

    @app.post(f"{api}/tasks/{{tid}}/answer")
    def answer_task(tid: uuid.UUID, body: AnswerIn, s: Session = S, _: str = O):
        return row(orchestrator.answer(s, tid, body.answer), *TASK_F)

    @app.post(f"{api}/tasks/{{tid}}/retry")
    def retry_task(tid: uuid.UUID, s: Session = S, _: str = O):
        return row(orchestrator.retry_task(s, tid), *TASK_F)

    @app.post(f"{api}/tasks/{{tid}}/cancel")
    def cancel_task(tid: uuid.UUID, s: Session = S, _: str = O):
        return row(orchestrator.cancel_task(s, tid), *TASK_F)

    # ---- approvals
    @app.get(f"{api}/approvals")
    def list_approvals(status: str | None = Query(default=None), s: Session = S, _: str = O):
        q = select(Approval).order_by(Approval.requested_at.desc())
        if status:
            q = q.where(Approval.status == status)
        return [row(a, *APPROVAL_F) for a in s.execute(q).scalars()]

    @app.get(f"{api}/approvals/{{aid}}")
    def get_approval(aid: uuid.UUID, s: Session = S, _: str = O):
        a = s.get(Approval, aid)
        if a is None:
            raise NotFound("approbation introuvable")
        return row(a, *APPROVAL_F)

    @app.post(f"{api}/approvals/{{aid}}/decision")
    def decide(aid: uuid.UUID, body: DecisionIn, s: Session = S, actor: str = O):
        return row(orchestrator.decide(s, aid, decision=body.decision, comment=body.comment, actor=actor), *APPROVAL_F)

    @app.post(f"{api}/approvals/{{aid}}/confirm")
    def confirm(aid: uuid.UUID, body: ConfirmIn, s: Session = S, actor: str = O):
        return row(orchestrator.confirm(s, aid, actor=actor, subject_hash=body.subject_hash), *APPROVAL_F)

    # ---- artefacts
    def _artifact(s: Session, aid: uuid.UUID) -> Artifact:
        a = s.get(Artifact, aid)
        if a is None:
            raise NotFound("artefact introuvable")
        return a

    @app.get(f"{api}/artifacts/{{aid}}")
    def get_artifact(aid: uuid.UUID, s: Session = S, _: str = O):
        a = _artifact(s, aid)
        return {**row(a, *ART_F), "metadata": jsonable(a.metadata_)}

    @app.get(f"{api}/artifacts/{{aid}}/content", response_class=PlainTextResponse)
    def artifact_content(aid: uuid.UUID, s: Session = S, _: str = O):
        a = _artifact(s, aid)
        headers = {"X-Artifact-Quarantined": "true"} if a.quarantined else {}
        return PlainTextResponse(store.read_text(a), headers={**headers, "X-Artifact-Sha256": a.sha256})

    # ---- registry
    @app.get(f"{api}/agents")
    def list_agents(s: Session = S, _: str = O):
        out = []
        for a in s.execute(select(Agent).order_by(Agent.code)).scalars():
            pol = s.execute(select(AgentPolicy).where(AgentPolicy.agent_code == a.code,
                                                      AgentPolicy.is_current.is_(True))).scalar_one_or_none()
            out.append({**row(a, "code", "name", "role", "capabilities", "version", "enabled", "suspended_by",
                              "suspended_until", "consecutive_failures"),
                        "policy": pol.policy if pol else None})
        return out

    @app.post(f"{api}/agents/{{code}}/suspend")
    def suspend_agent(code: str, s: Session = S, _: str = O):
        c = security.contain(s, measure="suspend_agent", target=code, severity="medium", applied_by="owner",
                             reason="suspension demandée par le propriétaire")
        return row(c, "id", "measure", "target", "active")

    @app.post(f"{api}/agents/{{code}}/resume")
    def resume_agent(code: str, s: Session = S, _: str = O):
        cs = s.execute(select(Containment).where(Containment.measure == "suspend_agent", Containment.target == code,
                                                 Containment.active.is_(True))).scalars().all()
        for c in cs:
            security.lift(s, c.id, actor="owner")
        ag = s.execute(select(Agent).where(Agent.code == code)).scalar_one()
        ag.suspended_by = ag.suspended_at = ag.suspended_until = None
        ag.consecutive_failures = 0
        return {"code": code, "lifted": len(cs)}

    @app.get(f"{api}/integrations")
    def list_integrations(s: Session = S, _: str = O):
        return [row(i, "code", "name", "kind", "version", "actions", "egress_domains", "enabled", "approved_by")
                for i in s.execute(select(Integration).order_by(Integration.code)).scalars()]

    @app.post(f"{api}/integrations", status_code=201)
    def register_integration(body: IntegrationIn, s: Session = S, _: str = O):
        if s.execute(select(Integration).where(Integration.code == body.code)).scalar_one_or_none():
            raise PlatformError("code déjà utilisé", code="conflict")
        integ = Integration(**body.model_dump(), enabled=False)
        s.add(integ)
        s.flush()
        audit.append(s, actor_id="owner", action="integration.registered", entity_type="integration",
                     entity_id=integ.code, after=body.model_dump())
        return row(integ, "code", "name", "kind", "enabled")

    @app.post(f"{api}/integrations/{{code}}/enable")
    def enable_integration(code: str, s: Session = S, _: str = O):
        return row(orchestrator.request_integration_enable(s, code), *APPROVAL_F)

    # ---- security
    @app.get(f"{api}/security/events")
    def sec_events(s: Session = S, _: str = O):
        return [row(e, "id", "detected_by", "rule", "severity", "mission_id", "task_id", "agent", "evidence",
                    "incident_id", "handled", "created_at")
                for e in s.execute(select(SecurityEvent).order_by(SecurityEvent.created_at.desc()).limit(200)).scalars()]

    @app.get(f"{api}/security/incidents")
    def incidents(s: Session = S, _: str = O):
        return [row(i, "id", "mission_id", "severity", "title", "status", "containment", "timeline", "opened_at")
                for i in s.execute(select(Incident).order_by(Incident.opened_at.desc())).scalars()]

    @app.get(f"{api}/security/containments")
    def containments(s: Session = S, _: str = O):
        return [row(c, "id", "measure", "target", "severity", "applied_by", "reason", "active", "created_at")
                for c in s.execute(select(Containment).order_by(Containment.created_at.desc())).scalars()]

    @app.post(f"{api}/security/containments/{{cid}}/lift")
    def lift(cid: uuid.UUID, s: Session = S, actor: str = O):
        return row(security.lift(s, cid, actor=actor), "id", "measure", "target", "active", "lifted_by")

    @app.post(f"{api}/security/kill-switch")
    def kill_switch(body: KillSwitchIn, s: Session = S, actor: str = O):
        if body.active:
            security.kill_switch(s, actor=actor, reason=body.reason or "kill switch propriétaire")
        else:
            for c in s.execute(select(Containment).where(Containment.measure == "kill_switch",
                                                         Containment.active.is_(True))).scalars().all():
                security.lift(s, c.id, actor=actor)
        return {"kill_switch": kill_switch_active(s)}

    @app.get(f"{api}/audit/verify")
    def verify(s: Session = S, _: str = O):
        return audit.verify(s)

    @app.post(f"{api}/worker/run")
    def run_worker(_: str = O):
        return {"progressed": runtime.run_until_idle()}

    # ---- minimal owner UI
    @app.get("/", response_class=HTMLResponse)
    def ui_home(request: Request, s: Session = S):
        try:
            owner(request, None)
        except HTTPException:
            return templates.TemplateResponse(request, "login.html", {})
        return templates.TemplateResponse(request, "home.html", {
            "missions": s.execute(select(Mission).order_by(Mission.created_at.desc())).scalars().all(),
            "approvals": s.execute(select(Approval).where(Approval.status == "pending")
                                   .order_by(Approval.requested_at)).scalars().all(),
            "events": s.execute(select(SecurityEvent).order_by(SecurityEvent.created_at.desc()).limit(20)).scalars().all(),
            "containments": s.execute(select(Containment).where(Containment.active.is_(True))).scalars().all(),
            "agents": s.execute(select(Agent).order_by(Agent.code)).scalars().all(),
            "kill_switch": kill_switch_active(s)})

    @app.post("/login")
    def ui_login(token: str = Form(...)):
        r = RedirectResponse("/", status_code=303)
        r.set_cookie("ap_owner", token, httponly=True, samesite="strict")
        return r

    @app.get("/ui/missions/{mid}", response_class=HTMLResponse)
    def ui_mission(mid: uuid.UUID, request: Request, s: Session = S, _: str = O):
        return templates.TemplateResponse(request, "mission.html", {"m": get_mission(mid, s, "owner")})

    @app.get("/ui/artifacts/{aid}", response_class=HTMLResponse)
    def ui_artifact(aid: uuid.UUID, request: Request, s: Session = S, _: str = O):
        a = _artifact(s, aid)
        return templates.TemplateResponse(request, "artifact.html", {"a": a, "text": store.read_text(a)})

    @app.post("/ui/missions")
    def ui_create(title: str = Form(...), brief: str = Form(...), urls: str = Form(""), deliverables: list[str] = Form([]),
                  s: Session = S, _: str = O):
        spec = {"deliverables": deliverables or ["report"],
                "sources": {"urls": [u.strip() for u in urls.splitlines() if u.strip()]}}
        m = orchestrator.create_mission(s, title=title, brief=brief, spec=spec)
        return RedirectResponse(f"/ui/missions/{m.id}", status_code=303)

    @app.post("/ui/approvals/{aid}")
    def ui_decide(aid: uuid.UUID, action: str = Form(...), comment: str = Form(""), s: Session = S, _: str = O):
        if action == "confirm":
            orchestrator.confirm(s, aid)
        else:
            orchestrator.decide(s, aid, decision=action, comment=comment or None)
        return RedirectResponse("/", status_code=303)

    @app.post("/ui/run")
    def ui_run(_: str = O):
        runtime.run_until_idle()
        return RedirectResponse("/", status_code=303)

    @app.post("/ui/kill-switch")
    def ui_kill(active: str = Form(...), s: Session = S, actor: str = O):
        kill_switch(KillSwitchIn(active=active == "1", reason="interface propriétaire"), s, actor)
        return RedirectResponse("/", status_code=303)

    return app
