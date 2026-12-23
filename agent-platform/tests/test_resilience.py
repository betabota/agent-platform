from sqlalchemy import select

from agentplatform import db, orchestrator, runtime
from agentplatform.models import Agent, Task
from conftest import pending


def _approved_mission(spec):
    with db.session_scope() as s:
        mid = orchestrator.create_mission(s, title="R", brief="brief", spec=spec).id
    runtime.run_until_idle()
    with db.session_scope() as s:
        orchestrator.decide(s, pending("G1")[0], decision="approve")
    return mid


def test_transient_failure_retried_then_escalated(platform, websrv):
    mid = _approved_mission({"sources": {"urls": [f"{websrv}/flaky"]}})
    runtime.run_until_idle()
    with db.session_scope() as s:
        t = s.execute(select(Task).where(Task.mission_id == mid, Task.kind == "research")).scalar_one()
        assert t.status == "escalated" and t.attempt == 3 and t.error["class"] == "transient"
        assert not s.execute(select(Task).where(Task.mission_id == mid, Task.kind == "analysis",
                                                Task.status != "pending")).scalars().all()
    with db.session_scope() as s:  # owner retries after fixing the source
        orchestrator.retry_task(s, t.id)
        t = s.get(Task, t.id)
        t.payload = {**t.payload, "urls": [], "documents": [{"title": "n", "text": "Texte de remplacement fourni par "
                                                                                   "le propriétaire pour la recherche."}]}
    runtime.run_until_idle()
    with db.session_scope() as s:
        assert s.get(Task, t.id).status == "succeeded"
        assert pending("G2")


def test_permanent_error_escalates_without_retry(platform):
    mid = _approved_mission({"data": {"x": [1, "deux", 3]}})
    runtime.run_until_idle()
    with db.session_scope() as s:
        t = s.execute(select(Task).where(Task.mission_id == mid, Task.kind == "analysis")).scalar_one()
        assert t.status == "escalated" and t.attempt == 1 and t.error["code"] == "invalid_data"


def test_circuit_breaker(platform, monkeypatch):
    monkeypatch.setattr(platform, "circuit_breaker_failures", 2)
    for _ in range(2):
        _approved_mission({"data": {"x": ["bad"]}})
        runtime.run_until_idle()
    with db.session_scope() as s:
        a3 = s.execute(select(Agent).where(Agent.code == "A3")).scalar_one()
        assert a3.suspended_by == "circuit_breaker" and a3.consecutive_failures == 2


def test_blocked_question_answered(platform):
    from agentplatform.errors import NeedsInput
    from agentplatform.agents.analysis import AnalysisAgent

    calls = {"n": 0}
    orig = AnalysisAgent.run

    def ask_once(self, ctx):
        calls["n"] += 1
        if not ctx.task.payload.get("answers"):
            raise NeedsInput("Quelle période analyser ?")
        return orig(self, ctx)

    import pytest
    mp = pytest.MonkeyPatch()
    mp.setattr(AnalysisAgent, "run", ask_once)
    try:
        mid = _approved_mission({})
        runtime.run_until_idle()
        with db.session_scope() as s:
            t = s.execute(select(Task).where(Task.mission_id == mid, Task.kind == "analysis")).scalar_one()
            assert t.status == "blocked" and t.payload["question"] == "Quelle période analyser ?"
            orchestrator.answer(s, t.id, "2025")
        runtime.run_until_idle()
        with db.session_scope() as s:
            assert s.get(Task, t.id).status == "succeeded"
    finally:
        mp.undo()


def test_idempotent_task_creation(platform):
    with db.session_scope() as s:
        mid = orchestrator.create_mission(s, title="I", brief="b").id
    with db.session_scope() as s:
        from agentplatform.models import Mission

        m = s.get(Mission, mid)
        t1 = orchestrator.create_task(s, m, agent="A2", kind="research", title="x", payload={}, idem="k1")
        t2 = orchestrator.create_task(s, m, agent="A2", kind="research", title="x", payload={}, idem="k1")
        assert t1.id == t2.id
