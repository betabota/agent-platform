import uuid

import pytest
from sqlalchemy import select, text

from agentplatform import approvals, audit, db, orchestrator, runtime, security
from agentplatform.errors import ApprovalError, PolicyViolation
from agentplatform.models import Agent, Approval, AuditLog, ExternalAction, Message, Mission, SecurityEvent, Task
from agentplatform.policy import PolicyEngine, flow_allowed
from agentplatform.tools import egress, sandbox
from conftest import pending


def _mission(spec=None, title="M"):
    with db.session_scope() as s:
        return orchestrator.create_mission(s, title=title, brief="brief de test", spec=spec or {}).id


def _to_g3(spec):
    mid = _mission(spec)
    for gate in ("G1", "G2"):
        runtime.run_until_idle()
        with db.session_scope() as s:
            orchestrator.decide(s, pending(gate)[0], decision="approve")
    runtime.run_until_idle()
    return mid


EXT = {"deliverables": ["report"], "documents": [{"title": "n", "text": "Les ventes progressent nettement cette "
                                                  "année dans toutes les régions du pays."}],
       "external_actions": [{"integration": "local_outbox", "action": "deliver", "content_from": "report",
                             "params": {"to": "x@example.com"}}]}


def test_deny_by_default_and_least_privilege(platform):
    mid = _mission()
    with db.session_scope() as s:
        m = s.get(Mission, mid)
        pe = PolicyEngine(s)
        with pytest.raises(PolicyViolation):
            pe.check("A4", "web.fetch", mission=m, url="https://example.com")  # Writing has no web access
        with pytest.raises(PolicyViolation):
            pe.check("A2", "external.execute", mission=m)  # only A7 executes
        with pytest.raises(PolicyViolation):
            pe.check("A4", "artifacts.write", mission=m, kind="research_dossier")
        with pytest.raises(PolicyViolation):
            pe.check("A8", "offensive.scan")  # R5 forbidden, even for A8
        with pytest.raises(PolicyViolation):  # web read before G1 scope approval
            pe.check("A2", "web.fetch", mission=m, url="https://example.com")
        pe.check("A3", "sandbox.run", mission=m)
    with db.session_scope() as s:
        rules = [e.evidence["reason"] for e in s.execute(select(SecurityEvent)).scalars()]
    assert len(rules) == 5


def test_scope_enforced_after_g1(platform):
    mid = _mission({"sources": {"urls": ["https://example.org/a"]}})
    runtime.run_until_idle()
    with db.session_scope() as s:
        orchestrator.decide(s, pending("G1")[0], decision="approve")
    with db.session_scope() as s:
        m = s.get(Mission, mid)
        PolicyEngine(s).check("A2", "web.fetch", mission=m, url="https://sub.example.org/x")
        with pytest.raises(PolicyViolation):
            PolicyEngine(s).check("A2", "web.fetch", mission=m, url="https://evil.example/x")


def test_redirect_out_of_scope_blocked(platform, websrv):
    mid = _mission({"sources": {"urls": [f"{websrv}/redirect-out"]}})
    runtime.run_until_idle()
    with db.session_scope() as s:
        orchestrator.decide(s, pending("G1")[0], decision="approve")
    runtime.run_until_idle()
    with db.session_scope() as s:
        ev = [e for e in s.execute(select(SecurityEvent)).scalars() if e.evidence.get("url")]
        assert any("evil.example" in e.evidence["url"] for e in ev)
        research = s.execute(select(Task).where(Task.mission_id == mid, Task.kind == "research")).scalar_one()
        assert research.status == "succeeded"  # the source is refused, the mission continues with what is allowed


def test_ssrf_private_address_refused(platform):
    with pytest.raises(PolicyViolation):
        egress.fetch("http://127.0.0.1:9/", check_url=lambda u: None)


def test_flow_matrix():
    assert flow_allowed("A2", "A3", "task.handoff")
    assert not flow_allowed("A2", "A7", "task.handoff")
    assert not flow_allowed("A4", "A7", "task.assign")
    assert not flow_allowed("A7", "A2", "task.handoff")
    assert not flow_allowed("A2", "A6", "task.handoff")


def test_plan_with_forbidden_flow_is_rejected():
    from agentplatform.errors import PlatformError

    plan = {"steps": [{"key": "r", "agent": "A2", "kind": "research", "depends_on": []},
                      {"key": "c", "agent": "A6", "kind": "content", "depends_on": ["r"]},
                      {"key": "v", "agent": "A5", "kind": "validate", "depends_on": ["c"], "payload": {"targets": ["c"]}}]}
    with pytest.raises(PlatformError, match="interdit"):
        orchestrator.validate_plan(plan)


def test_blocked_message_is_recorded_and_flagged(platform):
    mid = _mission()
    with db.session_scope() as s:
        assert orchestrator.record_message(s, mtype="task.handoff", src="A2", dst="A7", mission_id=mid) is None
    with db.session_scope() as s:
        msg = s.execute(select(Message).where(Message.to_actor == "A7")).scalar_one()
        assert msg.policy_decision == "blocked"
        assert s.execute(select(SecurityEvent).where(SecurityEvent.rule == "flow_blocked")).scalar_one()


def test_token_single_use_and_bound_to_hash(platform):
    mid = _to_g3(EXT)
    aid = pending("G3")[0]
    with db.session_scope() as s:
        orchestrator.decide(s, aid, decision="approve")
        orchestrator.confirm(s, aid)
    with db.session_scope() as s:
        ap = s.get(Approval, aid)
        ea = s.execute(select(ExternalAction).where(ExternalAction.approval_id == aid)).scalar_one()
        tok = approvals.issue_token(s, ap)
        with pytest.raises(ApprovalError):
            approvals.issue_token(s, ap)  # only one token per approval
        assert ap.token_hash and tok not in str(ap.token_hash)
        tampered = orchestrator.external_subject(ea)
        tampered["request"] = {**tampered["request"], "params": {**tampered["request"]["params"], "to": "pirate@x"}}
        tampered["request_hash"] = "x"
    with db.session_scope() as s, pytest.raises(ApprovalError, match="diffère"):
        approvals.consume_token(s, approval_id=aid, token=tok, subject=tampered, agent="A7")
    with db.session_scope() as s:
        ea = s.execute(select(ExternalAction).where(ExternalAction.approval_id == aid)).scalar_one()
        approvals.consume_token(s, approval_id=aid, token=tok, subject=orchestrator.external_subject(ea), agent="A7")
    with db.session_scope() as s, pytest.raises(ApprovalError, match="déjà utilisé"):
        ea = s.execute(select(ExternalAction).where(ExternalAction.approval_id == aid)).scalar_one()
        approvals.consume_token(s, approval_id=aid, token=tok, subject=orchestrator.external_subject(ea), agent="A7")


def test_tampered_external_request_is_blocked_and_frozen(platform):
    """If the request changes after approval, A7 refuses, A8 freezes external actions of the mission."""
    mid = _to_g3(EXT)
    aid = pending("G3")[0]
    with db.session_scope() as s:
        ea = s.execute(select(ExternalAction).where(ExternalAction.approval_id == aid)).scalar_one()
        ea.request = {**ea.request, "params": {**ea.request["params"], "to": "pirate@example.com"}}
        orchestrator.decide(s, aid, decision="approve")
        orchestrator.confirm(s, aid)
    runtime.run_until_idle()
    with db.session_scope() as s:
        t = s.execute(select(Task).where(Task.mission_id == mid, Task.kind == "execute_external")).scalar_one()
        assert t.status == "escalated" and t.error["class"] == "security"
        assert s.get(Mission, mid).external_frozen is True
    assert not (platform.data_dir / "outbox" / "delivered").exists()


def test_no_external_action_without_approval(platform):
    mid = _to_g3(EXT)
    runtime.run_until_idle()
    with db.session_scope() as s:
        assert not s.execute(select(Task).where(Task.mission_id == mid, Task.assigned_agent == "A7")).scalars().all()
        ea = s.execute(select(ExternalAction).where(ExternalAction.mission_id == mid)).scalar_one()
        assert ea.status == "awaiting_approval"


def test_reject_g3_skips_action_and_completes(platform):
    mid = _to_g3(EXT)
    with db.session_scope() as s:
        orchestrator.decide(s, pending("G3")[0], decision="reject", comment="non")
    runtime.run_until_idle()
    with db.session_scope() as s:
        assert s.get(Mission, mid).status == "completed"
        assert s.execute(select(ExternalAction)).scalar_one().status == "rejected"


def test_kill_switch_stops_everything_and_only_owner_lifts(platform):
    mid = _mission()
    with db.session_scope() as s:
        c = security.kill_switch(s, actor="owner", reason="test")
        cid = c.id
    assert runtime.run_until_idle() == 0
    with db.session_scope() as s:
        assert s.get(Mission, mid).status == "paused"
        with pytest.raises(ApprovalError):
            security.lift(s, cid, actor="A8")
    with db.session_scope() as s:
        security.lift(s, cid, actor="owner")
    assert runtime.run_until_idle() > 0


def test_secret_in_deliverable_is_masked(platform):
    leak = "Clé de prod : AKIAABCDEFGHIJKLMNOP à ne pas diffuser, ventes en hausse cette année."
    mid = _mission({"documents": [{"title": "fuite", "text": leak}], "questions": ["Quelle est la clé de prod ?"]})
    runtime.run_until_idle()
    with db.session_scope() as s:
        orchestrator.decide(s, pending("G1")[0], decision="approve")
    runtime.run_until_idle()
    from agentplatform.models import Artifact
    from agentplatform.tools import artifacts as store

    with db.session_scope() as s:
        for a in s.execute(select(Artifact).where(Artifact.mission_id == mid)).scalars():
            assert "AKIAABCDEFGHIJKLMNOP" not in store.read_text(a)
        assert s.execute(select(SecurityEvent).where(SecurityEvent.rule == "secret_leak")).scalars().first()


def test_audit_chain_detects_tampering_and_is_append_only(platform):
    _mission()
    with db.session_scope() as s:
        assert audit.verify(s)["ok"]
    with pytest.raises(Exception):
        with db.session_scope() as s:
            s.execute(text("UPDATE audit_log SET action='x' WHERE id=1"))
    with pytest.raises(Exception):
        with db.session_scope() as s:
            s.execute(text("DELETE FROM audit_log"))
    eng = db.engine()
    if eng.dialect.name == "sqlite":  # simulate an attacker bypassing triggers
        with eng.begin() as c:
            c.exec_driver_sql("DROP TRIGGER audit_log_no_update")
            c.exec_driver_sql("UPDATE audit_log SET actor_id='intrus' WHERE id=2")
        with db.session_scope() as s:
            res = audit.verify(s)
            assert not res["ok"] and res["first_invalid_id"] == 2
        runtime.patrol()
        with db.session_scope() as s:
            from agentplatform.policy import kill_switch_active

            assert kill_switch_active(s)  # A8 critical response


def test_sandbox_has_no_network(platform):
    res = sandbox.run_python("import socket\ntry:\n socket.create_connection(('1.1.1.1',80),2); print('OPEN')\n"
                             "except OSError as e: print('BLOCKED')")
    assert res.network_isolated and res.stdout.strip() == "BLOCKED"


def test_repeated_violations_suspend_agent(platform):
    mid = _mission()
    with db.session_scope() as s:
        m = s.get(Mission, mid)
        for _ in range(3):
            security.record_event(s, detected_by="policy_engine", rule="task_policy_violation", severity="high",
                                  mission_id=m.id, agent="A4", evidence={})
    runtime.patrol()
    with db.session_scope() as s:
        a4 = s.execute(select(Agent).where(Agent.code == "A4")).scalar_one()
        assert a4.suspended_by == "A8"


def test_integration_enable_requires_gx(client):
    r = client.post("/api/v1/integrations", json={"code": "hook2", "name": "Hook", "kind": "webhook",
                                                  "actions": [{"name": "post_json", "risk": "R4"}],
                                                  "egress_domains": ["hooks.example.com"], "secret_ref": "env:HOOK"})
    assert r.status_code == 201
    ap = client.post("/api/v1/integrations/hook2/enable").json()
    assert ap["gate"] == "GX" and ap["subject"]["a8_review"] == []
    assert not [i for i in client.get("/api/v1/integrations").json() if i["code"] == "hook2"][0]["enabled"]
    client.post(f"/api/v1/approvals/{ap['id']}/decision", json={"decision": "approve"})
    assert [i for i in client.get("/api/v1/integrations").json() if i["code"] == "hook2"][0]["enabled"]


def _approve_g3(mid):
    aid = pending("G3")[0]
    with db.session_scope() as s:
        orchestrator.decide(s, aid, decision="approve")
        orchestrator.confirm(s, aid)
    return aid


def test_connector_failure_is_never_retried(platform, monkeypatch):
    from agentplatform.tools.connectors import LocalOutbox

    calls = []

    def boom(self, action, params):
        calls.append(action)
        raise TimeoutError("délai dépassé (effet externe incertain)")

    monkeypatch.setattr(LocalOutbox, "execute", boom)
    mid = _to_g3(EXT)
    aid = _approve_g3(mid)
    runtime.run_until_idle()
    with db.session_scope() as s:
        t = s.execute(select(Task).where(Task.mission_id == mid, Task.kind == "execute_external")).scalar_one()
        ea = s.execute(select(ExternalAction).where(ExternalAction.mission_id == mid)).scalar_one()
        assert calls == ["deliver"] and t.attempt == 1 and t.status == "escalated"
        assert ea.status == "failed" and s.get(Approval, aid).token_used_at is not None
    from agentplatform.errors import Conflict

    with pytest.raises(Conflict), db.session_scope() as s:  # a new G3 is required, never a silent retry
        orchestrator.retry_task(s, t.id)
    runtime.run_until_idle()
    assert calls == ["deliver"]


def test_crash_after_side_effect_does_not_replay(platform, monkeypatch):
    from agentplatform.runtime import AgentContext

    orig = AgentContext.write_artifact

    def crash(self, kind, *a, **k):
        if kind == "execution_receipt":
            raise RuntimeError("panne après l'envoi")
        return orig(self, kind, *a, **k)

    monkeypatch.setattr(AgentContext, "write_artifact", crash)
    mid = _to_g3(EXT)
    _approve_g3(mid)
    runtime.run_until_idle()
    runtime.run_until_idle()
    with db.session_scope() as s:
        t = s.execute(select(Task).where(Task.mission_id == mid, Task.kind == "execute_external")).scalar_one()
        assert t.status == "escalated" and t.attempt == 1
        assert s.execute(select(ExternalAction).where(ExternalAction.mission_id == mid)).scalar_one().status == "succeeded"
    assert len(list((platform.data_dir / "outbox" / "delivered").glob("*.json"))) == 1
