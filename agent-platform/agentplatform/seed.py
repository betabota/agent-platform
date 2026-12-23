from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import audit
from .defaults import AGENTS, GLOBAL_CONTEXT, INTEGRATIONS, POLICIES
from .models import Agent, AgentPolicy, Integration, PlatformState, ProjectContext


def seed(s: Session) -> None:
    for a in AGENTS:
        if s.execute(select(Agent).where(Agent.code == a["code"])).scalar_one_or_none():
            continue
        s.add(Agent(**a))
        s.flush()
        s.add(AgentPolicy(agent_code=a["code"], version=1, policy=POLICIES[a["code"]], approved_by="bootstrap"))
        audit.append(s, actor_id="system", action="agent.registered", entity_type="agent", entity_id=a["code"], after=a)
    for i in INTEGRATIONS:
        if s.execute(select(Integration).where(Integration.code == i["code"])).scalar_one_or_none():
            continue
        s.add(Integration(**i))
        audit.append(s, actor_id="system", action="integration.registered", entity_type="integration",
                     entity_id=i["code"], after=i)
    for key, value in GLOBAL_CONTEXT.items():
        if s.execute(select(ProjectContext).where(ProjectContext.scope == "global", ProjectContext.key == key)).first():
            continue
        s.add(ProjectContext(scope="global", key=key, version=1, value=value, updated_by="bootstrap",
                             approved_by="bootstrap"))
    if s.get(PlatformState, "kill_switch") is None:
        s.add(PlatformState(key="kill_switch", value={"active": False}))
    s.flush()
