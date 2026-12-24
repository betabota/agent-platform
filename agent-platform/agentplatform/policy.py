"""Policy engine (§5): deny by default, risk levels, flow matrix (§4.3)."""
from __future__ import annotations

import fnmatch
import json
from importlib import resources
from typing import Any
from urllib.parse import urlparse

import jsonschema
from sqlalchemy import select
from sqlalchemy.orm import Session

from .enums import Severity
from .errors import PolicyViolation
from .models import Agent, AgentPolicy, Containment, Mission, PlatformState
from .util import as_utc, utcnow

TOOL_RISK = {
    "artifacts.read": "R0", "context.read": "R0", "audit.read": "R0",
    "artifacts.write": "R1", "sandbox.run": "R1", "llm.complete": "R1", "tasks.create": "R1",
    "approvals.request": "R1", "external.propose": "R1", "context.write": "R1",
    "security.contain": "R1", "security.event": "R1",
    "web.search": "R2", "web.fetch": "R2",
    "external.execute": "R3",
}

FORBIDDEN_TOOLS = {"offensive.scan", "credential.harvest", "security.bypass", "exploit.run"}

AGENT_RE = r"^A[0-9]+$"
_CORE_AGENTS = {"M1", "A2", "A3", "A4", "A5", "A6", "A7", "A8"}

# (from, to) -> allowed message types ; §4.3
FLOW_MATRIX: dict[tuple[str, str], set[str]] = {}


def _allow(src: str, dsts: list[str], types: set[str]) -> None:
    for d in dsts:
        FLOW_MATRIX.setdefault((src, d), set()).update(types)


_RESULT = {"task.result", "task.progress", "task.error", "task.question", "task.request"}
_allow("M1", ["A2", "A3", "A4", "A5", "A6", "A7"], {"task.assign", "task.cancel"})
_allow("M1", ["A8"], {"task.progress"})
_allow("M1", ["owner"], {"approval.request", "task.result"})
for a in ["A2", "A3", "A4", "A5", "A6", "A7"]:
    _allow(a, ["M1"], _RESULT)
_allow("A2", ["A3", "A4"], {"task.handoff"})
_allow("A3", ["A4", "A5", "A6"], {"task.handoff"})
_allow("A4", ["A5"], {"task.handoff"})
_allow("A6", ["A5"], {"task.handoff"})
_allow("A3", ["A7"], {"task.handoff"})
_allow("A4", ["A7"], {"task.handoff"})
_allow("A7", ["A3", "A4", "A5"], {"task.handoff"})
for a in ["A2", "A3", "A4", "A6", "A7"]:
    _allow(a, ["M1"], {"task.handoff"})  # owner checkpoints run by M1
_allow("A8", ["M1"], {"security.event", "security.containment"})
_allow("A8", ["A2", "A3", "A4", "A5", "A6", "A7"], {"security.containment"})
_allow("A8", ["owner"], {"security.event", "approval.request"})
_allow("A8", ["core"], {"security.containment", "approval.request"})
_allow("core", ["M1", "A8"], {"approval.decided"})
_allow("owner", ["M1"], {"task.result"})


def flow_allowed(src: str, dst: str, mtype: str) -> bool:
    return mtype in FLOW_MATRIX.get((src, dst), set())


_schema_cache: dict | None = None


def message_schema() -> dict:
    global _schema_cache
    if _schema_cache is None:
        _schema_cache = json.loads(resources.files("agentplatform").joinpath("schemas/agent-message.schema.json").read_text())
    return _schema_cache


def validate_envelope(env: dict) -> None:
    jsonschema.validate(env, message_schema())


def domain_of(url: str) -> str:
    return (urlparse(url).hostname or "").lower()


def domain_matches(host: str, patterns: list[str]) -> bool:
    host = host.lower()
    for p in patterns:
        p = p.lower().strip()
        if not p:
            continue
        if host == p or host.endswith("." + p) or fnmatch.fnmatch(host, p):
            return True
    return False


def kill_switch_active(s: Session) -> bool:
    st = s.get(PlatformState, "kill_switch")
    return bool(st and st.value.get("active"))


def blocked_domains(s: Session) -> list[str]:
    rows = s.execute(select(Containment.target).where(
        Containment.measure == "block_domain", Containment.active.is_(True))).scalars()
    return list(rows)


class PolicyEngine:
    def __init__(self, s: Session):
        self.s = s

    def policy_for(self, agent_code: str) -> dict:
        row = self.s.execute(select(AgentPolicy).where(
            AgentPolicy.agent_code == agent_code, AgentPolicy.is_current.is_(True))).scalar_one_or_none()
        return row.policy if row else {"allow": [], "deny": [{"tool": "*"}]}

    def _deny(self, agent: str, tool: str, reason: str, *, mission_id=None, task_id=None, severity="medium", **ev):
        from . import security

        security.record_event(
            self.s, detected_by="policy_engine", rule="policy_denied", severity=severity,
            mission_id=mission_id, task_id=task_id, agent=agent,
            evidence={"tool": tool, "reason": reason, **ev},
        )
        raise PolicyViolation(f"{agent}: {tool} refusé ({reason})", code="policy_denied", tool=tool, reason=reason)

    def check(
        self,
        agent_code: str,
        tool: str,
        *,
        mission: Mission | None = None,
        task_id: Any = None,
        kind: str | None = None,
        url: str | None = None,
        gate: str | None = None,
        usage: int | None = None,
    ) -> dict:
        mid = mission.id if mission else None
        if tool in FORBIDDEN_TOOLS:
            self._deny(agent_code, tool, "R5 interdit", mission_id=mid, task_id=task_id, severity="high")
        agent = self.s.execute(select(Agent).where(Agent.code == agent_code)).scalar_one_or_none()
        if agent is None or not agent.enabled:
            self._deny(agent_code, tool, "agent inconnu ou désactivé", mission_id=mid, task_id=task_id)
        if agent.suspended_at and (agent.suspended_until is None or as_utc(agent.suspended_until) > utcnow()):
            self._deny(agent_code, tool, "agent suspendu", mission_id=mid, task_id=task_id)
        risk = TOOL_RISK.get(tool, "R5")
        if risk >= "R2" and kill_switch_active(self.s):
            self._deny(agent_code, tool, "kill switch actif", mission_id=mid, task_id=task_id)
        policy = self.policy_for(agent_code)
        rule = next((r for r in policy.get("allow", []) if r.get("tool") == tool), None)
        if rule is None:
            self._deny(agent_code, tool, "absent de la politique (refus par défaut)", mission_id=mid, task_id=task_id)
        if kind is not None and "kinds" in rule and kind not in rule["kinds"]:
            self._deny(agent_code, tool, f"type d'artefact '{kind}' non autorisé", mission_id=mid, task_id=task_id)
        if gate is not None and "gates" in rule and gate not in rule["gates"]:
            self._deny(agent_code, tool, f"porte {gate} non autorisée", mission_id=mid, task_id=task_id)
        if rule.get("requires") == "mission_scope":
            if mission is None:
                self._deny(agent_code, tool, "lecture externe hors mission", task_id=task_id)
            if mission.external_frozen:
                self._deny(agent_code, tool, "actions externes gelées", mission_id=mid, task_id=task_id)
            scope = mission.external_read_scope or {}
            if not scope.get("approved"):
                self._deny(agent_code, tool, "périmètre de lecture externe non approuvé (G1)", mission_id=mid, task_id=task_id)
            if url is not None:
                host = domain_of(url)
                if domain_matches(host, blocked_domains(self.s)):
                    self._deny(agent_code, tool, f"domaine bloqué par A8 : {host}", mission_id=mid, task_id=task_id,
                               severity="high", url=url)
                if not domain_matches(host, scope.get("domains", [])):
                    self._deny(agent_code, tool, f"domaine hors périmètre : {host}", mission_id=mid, task_id=task_id,
                               severity="high", url=url)
            limit = (rule.get("limits") or {}).get("requests_per_task")
            if limit is not None and usage is not None and usage >= limit:
                self._deny(agent_code, tool, "limite de requêtes atteinte", mission_id=mid, task_id=task_id)
            max_req = scope.get("max_requests")
            used = (mission.usage or {}).get("web_requests", 0)
            if max_req is not None and used >= max_req:
                self._deny(agent_code, tool, "budget de requêtes de la mission atteint", mission_id=mid, task_id=task_id)
        return {"risk": risk, "rule": rule}

    def check_flow(self, src: str, dst: str, mtype: str, *, mission_id=None, task_id=None) -> None:
        if not flow_allowed(src, dst, mtype):
            from . import security

            security.record_event(
                self.s, detected_by="policy_engine", rule="flow_blocked", severity=Severity.MEDIUM.value,
                mission_id=mission_id, task_id=task_id, agent=src if src.startswith(("A", "M")) else None,
                evidence={"from": src, "to": dst, "type": mtype},
            )
            raise PolicyViolation(f"flux {src} → {dst} ({mtype}) interdit", code="flow_blocked")
