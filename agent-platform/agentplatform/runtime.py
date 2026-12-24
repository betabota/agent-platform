"""Agent runtime: tool context (policy-enforced) and the worker loop (§10)."""
from __future__ import annotations

import logging
import time
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import approvals, audit, db, orchestrator, security
from .config import get_settings
from .enums import TaskStatus
from .errors import AgentError, ApprovalError, NeedsInput, PlatformError, PolicyViolation
from .llm import LLMResult, get_provider
from .models import Approval, Artifact, Execution, Mission, ProjectContext, Task
from .tools import artifacts as artifact_store
from .tools import egress, sandbox
from .util import hash_obj, utcnow

log = logging.getLogger("agentplatform.runtime")


class AgentContext:
    def __init__(self, s: Session, task: Task, agent: str, token: str | None = None):
        self.s, self.task, self.agent, self.token = s, task, agent, token
        self.mission: Mission = s.get(Mission, task.mission_id)
        self.policy = orchestrator.PolicyEngine(s)
        self.web_requests = 0
        self.execution_ids: list[str] = []

    # -- bookkeeping
    def _exec(self, kind: str, tool: str, risk: str, input_obj: Any, **kw) -> Execution:
        ex = Execution(task_id=self.task.id, agent=self.agent, attempt=self.task.attempt, kind=kind, tool=tool,
                       risk=risk, input_digest=hash_obj(input_obj), **kw)
        self.s.add(ex)
        self.s.flush()
        self.execution_ids.append(str(ex.id))
        return ex

    def _finish(self, ex: Execution, status: str, output: str = "", exit_code: int | None = None, **metrics) -> None:
        ex.status, ex.output, ex.exit_code, ex.finished_at = status, security.mask_secrets(output)[:20000], exit_code, utcnow()
        ex.metrics = metrics

    def _bump_usage(self, key: str, n: int) -> None:
        self.mission.usage = {**self.mission.usage, key: self.mission.usage.get(key, 0) + n}

    # -- artefacts
    def read_artifact(self, artifact_id: str | uuid.UUID) -> tuple[Artifact, str]:
        art = self.s.get(Artifact, uuid.UUID(str(artifact_id)))
        if art is None:
            raise AgentError("dependency", "artifact_missing", f"artefact introuvable : {artifact_id}")
        rule = self.policy.check(self.agent, "artifacts.read", mission=self.mission, task_id=self.task.id)["rule"]
        scope = rule.get("scope", "mission")
        if scope == "mission" and art.mission_id != self.mission.id:
            raise PolicyViolation("lecture hors mission refusée", code="cross_mission_read")
        if scope == "approved_action" and self.task.kind != "execute_external":
            scope = "mission"  # A7 internal technical work (implement) reads its own mission only
        if scope == "mission" and art.mission_id != self.mission.id:
            raise PolicyViolation("lecture hors mission refusée", code="cross_mission_read")
        if scope == "approved_action":
            ap = self.s.get(Approval, self.task.approval_id) if self.task.approval_id else None
            if ap is None or str(art.id) not in ap.artifact_ids:
                raise PolicyViolation("A7 ne lit que les artefacts de l'action approuvée", code="a7_scope")
        if art.quarantined and scope != "all":
            raise PolicyViolation(f"artefact {art.id} en quarantaine", code="artifact_quarantined")
        return art, artifact_store.read_text(art)

    def inputs(self, kind: str | None = None) -> list[tuple[Artifact, str]]:
        out = []
        for inp in self.task.payload.get("inputs", []):
            for aid in inp.get("artifacts", []):
                art = self.s.get(Artifact, uuid.UUID(aid))
                if art is None or (kind and art.kind != kind):
                    continue
                if art.quarantined:
                    continue  # never consume quarantined content
                out.append(self.read_artifact(aid))
        return out

    def write_artifact(self, kind: str, name: str, content: str | bytes, *, mime_type: str = "text/markdown",
                       trust: str = "internal", metadata: dict | None = None) -> Artifact:
        self.policy.check(self.agent, "artifacts.write", mission=self.mission, task_id=self.task.id, kind=kind)
        if isinstance(content, str):
            leaks = security.scan_secrets(content)
            if leaks:
                security.record_event(self.s, detected_by="core", rule="secret_leak", severity="high",
                                      mission_id=self.mission.id, task_id=self.task.id, agent=self.agent,
                                      evidence={"patterns": leaks, "artifact_name": name})
                content = security.mask_secrets(content)
        return artifact_store.write(self.s, mission_id=self.mission.id, task_id=self.task.id, agent=self.agent,
                                    kind=kind, name=name, content=content, mime_type=mime_type, trust=trust,
                                    metadata=metadata)

    # -- tools
    def web_fetch(self, url: str, headers: dict | None = None) -> egress.FetchResult:
        def check(u: str) -> None:
            self.policy.check(self.agent, "web.fetch", mission=self.mission, task_id=self.task.id, url=u,
                              usage=self.web_requests)

        ex = self._exec("tool", "web.fetch", "R2", {"url": url})
        try:
            res = egress.fetch(url, check_url=check, headers=headers)
        except (AgentError, PolicyViolation) as e:
            self._finish(ex, "blocked" if isinstance(e, PolicyViolation) else "failed", str(e))
            raise
        finally:
            self.web_requests += 1
            self._bump_usage("web_requests", 1)
        self._finish(ex, "succeeded", f"{res.status} {res.url} ({len(res.text)} car.)", 0, bytes=len(res.text))
        return res

    def sandbox(self, code: str, data: dict | None = None) -> dict:
        self.policy.check(self.agent, "sandbox.run", mission=self.mission, task_id=self.task.id)
        ex = self._exec("sandbox", "sandbox.run", "R1", {"code": code, "data": data})
        try:
            out = sandbox.run_json(code, data)
        except AgentError as e:
            self._finish(ex, "failed", e.message)
            raise
        self._finish(ex, "succeeded", str(out)[:2000], 0)
        return out

    @property
    def generative(self) -> bool:
        return get_provider().generative

    def llm(self, system: str, prompt: str, max_tokens: int = 2000) -> LLMResult:
        self.policy.check(self.agent, "llm.complete", mission=self.mission, task_id=self.task.id)
        max_tok = self.mission.budget.get("max_llm_tokens")
        if max_tok is not None and self.mission.usage.get("llm_tokens", 0) >= max_tok:
            raise AgentError("permanent", "budget_exceeded", "budget de jetons LLM de la mission épuisé")
        ex = self._exec("llm", "llm.complete", "R1", {"system": system, "prompt": prompt})
        res = get_provider().complete(system, prompt, max_tokens=max_tokens)
        self._bump_usage("llm_tokens", res.tokens_in + res.tokens_out)
        self._finish(ex, "succeeded", res.text[:2000], 0, model=res.model, tokens_in=res.tokens_in,
                     tokens_out=res.tokens_out)
        return res

    def context(self, key: str) -> Any:
        self.policy.check(self.agent, "context.read", mission=self.mission, task_id=self.task.id)
        row = self.s.execute(select(ProjectContext).where(
            ProjectContext.key == key, ProjectContext.is_current.is_(True),
            (ProjectContext.mission_id == self.mission.id) | (ProjectContext.scope == "global"))
            .order_by(ProjectContext.scope.desc())).scalars().first()
        return row.value if row else None


def _impl(code: str):
    from .agents import AGENTS

    return AGENTS[code]


def run_once(agent_code: str) -> bool:
    with db.session_scope() as s:
        t = orchestrator.claim(s, agent_code)
        if t is None:
            return False
        tid = t.id
    with db.session_scope() as s:
        t = s.get(Task, tid)
        try:
            token = None
            if t.kind == "execute_external" and t.approval_id:
                token = approvals.issue_token(s, s.get(Approval, t.approval_id))
            ctx = AgentContext(s, t, agent_code, token=token)
            result = _impl(agent_code)().run(ctx)
            result.setdefault("status", "succeeded")
            result.setdefault("execution_ids", ctx.execution_ids)
            orchestrator.complete(s, t, result)
        except NeedsInput as e:
            s.rollback()
            orchestrator.block(s, s.get(Task, tid), e.question)
        except Exception as e:  # noqa: BLE001 — every failure is classified (§12)
            s.rollback()
            t = s.get(Task, tid)
            if t.status != TaskStatus.RUNNING.value:
                return True
            if isinstance(e, AgentError):
                cls, code, msg, details = e.error_class, e.code, e.message, None
            elif isinstance(e, ApprovalError):
                cls, code, msg, details = "security", e.code, e.message, e.details
            elif isinstance(e, PolicyViolation):
                cls, code, msg, details = "policy_violation", e.code, e.message, e.details
            elif isinstance(e, PlatformError):
                cls, code, msg, details = "validation", e.code, e.message, e.details
            else:
                log.exception("agent %s crashed on task %s", agent_code, tid)
                cls, code, msg, details = "permanent", "internal_error", f"{type(e).__name__}: {e}", None
            orchestrator.fail(s, t, error_class=cls, code=code, message=msg, details=details)
    return True


def patrol() -> dict:
    from .agents.security_defense import SecurityDefenseAgent

    with db.session_scope() as s:
        return SecurityDefenseAgent().patrol(s)


def run_cycle() -> int:
    progressed = 0
    with db.session_scope() as s:
        orchestrator.tick(s)
    patrol()
    for code in ["M1", "A2", "A3", "A4", "A6", "A5", "A7"]:
        while run_once(code):
            progressed += 1
            patrol()
    return progressed


def run_until_idle(max_cycles: int = 50) -> int:
    total = 0
    for _ in range(max_cycles):
        n = run_cycle()
        total += n
        if n == 0:
            break
    return total


def worker_forever() -> None:  # pragma: no cover - long running
    poll = get_settings().worker_poll_s
    log.info("worker démarré")
    while True:
        try:
            if run_cycle() == 0:
                time.sleep(poll)
        except Exception:
            log.exception("cycle worker en erreur")
            time.sleep(poll * 5)
