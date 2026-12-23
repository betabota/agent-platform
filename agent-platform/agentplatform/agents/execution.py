"""A7 — Execution: the only agent that acts externally, with a single-use token bound to the approved hash."""
from __future__ import annotations

import json

from sqlalchemy import select

from .. import approvals, audit
from ..errors import AgentError, PolicyViolation
from ..models import ExternalAction, Integration
from ..orchestrator import external_subject
from ..tools.connectors import get_connector
from ..util import utcnow
from .base import BaseAgent


class ExecutionAgent(BaseAgent):
    code = "A7"

    def run(self, ctx) -> dict:
        t, s = ctx.task, ctx.s
        ea = s.get(ExternalAction, t.external_action_id)
        ctx.policy.check("A7", "external.execute", mission=ctx.mission, task_id=t.id)
        if ctx.mission.external_frozen or ea.status == "frozen":
            raise PolicyViolation("actions externes gelées sur cette mission", code="frozen")
        approvals.consume_token(s, approval_id=t.approval_id, token=ctx.token or "", subject=external_subject(ea),
                                agent="A7", task_id=t.id)
        integ = s.execute(select(Integration).where(Integration.code == ea.integration)).scalar_one()
        connector = get_connector(integ)
        ea.status = "executing"
        ex = ctx._exec("external", f"{ea.integration}.{ea.action}", ea.risk, ea.request, external_action_id=ea.id)
        # Token consumption and the "executing" state are committed BEFORE the side effect: a later rollback can
        # never make an approval reusable, and an action is never retried automatically.
        s.commit()
        try:
            receipt = connector.execute(ea.action, ea.request["params"])
        except Exception as e:
            s.rollback()
            ea, ex = s.get(ExternalAction, ea.id), s.merge(ex)
            ea.status, ea.error = "failed", {"message": str(e)[:1000]}
            ctx._finish(ex, "failed", str(e))
            audit.append(s, actor_id="A7", action="external_action.failed", entity_type="external_action",
                         entity_id=ea.id, mission_id=ea.mission_id, after={"error": str(e)[:500]})
            s.commit()
            raise AgentError("permanent", "external_action_failed",
                             f"échec de {ea.integration}.{ea.action} : {e} — nouvelle approbation requise",
                             retryable=False) from e
        ea.status, ea.receipt, ea.executed_at = "succeeded", receipt, utcnow()
        ctx._finish(ex, "succeeded", json.dumps(receipt, ensure_ascii=False)[:2000], 0)
        audit.append(s, actor_id="A7", action="external_action.executed", entity_type="external_action",
                     entity_id=ea.id, mission_id=ea.mission_id, after={"receipt": receipt, "at": utcnow().isoformat()})
        s.commit()
        art = ctx.write_artifact("execution_receipt", f"recu-{ea.integration}-{ea.action}",
                                 json.dumps({"external_action_id": str(ea.id), "receipt": receipt}, ensure_ascii=False,
                                            indent=2), mime_type="application/json")
        return {"summary": f"{ea.integration}.{ea.action} exécutée", "receipt": receipt,
                "output_artifacts": [str(art.id)], "confidence": "high"}
