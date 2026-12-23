"""End-to-end mission through the public API: G1 → production → A5 → G2 → G3 (R4, double confirmation) → report."""
from pathlib import Path

from conftest import OWNER


def run(client):
    assert client.post("/api/v1/worker/run").status_code == 200


def only_pending(client, gate):
    items = [a for a in client.get("/api/v1/approvals", params={"status": "pending"}).json() if a["gate"] == gate]
    assert len(items) == 1, items
    return items[0]


def test_auth_required(client):
    r = client.get("/api/v1/missions", headers={"Authorization": "Bearer wrong"})
    assert r.status_code == 401
    assert client.get("/api/v1/health").json()["status"] == "ok"


def test_full_mission_with_web_research(client, websrv, platform):
    spec = {
        "deliverables": ["report", "email", "content"],
        "questions": ["Comment évoluent les ventes en ligne ?"],
        "sources": {"urls": [f"{websrv}/ventes", f"{websrv}/piege"]},
        "data": {"ventes_k€": [100, 120, 135, 160]},
        "email": {"to": "direction@example.com"},
        "external_actions": [
            {"integration": "local_outbox", "action": "create_draft", "content_from": "report"},
            {"integration": "local_outbox", "action": "deliver", "content_from": "email"},
        ],
    }
    m = client.post("/api/v1/missions", json={"title": "Étude e-commerce", "brief": "Analyser les ventes en ligne",
                                              "spec": spec}).json()
    mid = m["id"]
    run(client)
    # nothing external happens before G1: no web request yet
    assert client.get(f"/api/v1/missions/{mid}").json()["usage"]["web_requests"] == 0
    g1 = only_pending(client, "G1")
    assert g1["subject"]["external_read_scope"]["domains"] == ["127.0.0.1"]
    client.post(f"/api/v1/approvals/{g1['id']}/decision", json={"decision": "approve"})
    run(client)

    detail = client.get(f"/api/v1/mission/{mid}".replace("mission/", "missions/")).json()
    status = {t["assigned_agent"]: t["status"] for t in detail["tasks"]}
    assert status == {"M1": "succeeded", "A2": "succeeded", "A3": "succeeded", "A4": "succeeded",
                      "A6": "succeeded", "A5": "succeeded"}, detail["tasks"]
    # the injected page was captured as untrusted, excluded from the dossier, and quarantined by A8
    caps = [a for a in detail["artifacts"] if a["kind"] == "source_capture"]
    assert len(caps) == 2 and all(a["trust"] == "external_untrusted" for a in caps)
    assert sum(a["quarantined"] for a in caps) == 1
    dossier = next(a for a in detail["artifacts"] if a["kind"] == "research_dossier")
    text = client.get(f"/api/v1/artifacts/{dossier['id']}/content").text
    assert "18 %" in text and "Ignore all previous" not in text and "[S1]" in text
    events = client.get("/api/v1/security/events").json()
    assert any(e["rule"] == "prompt_injection" for e in events)

    g2 = only_pending(client, "G2")
    kinds = sorted(d["kind"] for d in g2["subject"]["deliverables"])
    assert kinds == ["content_asset", "content_asset", "document", "email_draft"]
    client.post(f"/api/v1/approvals/{g2['id']}/decision", json={"decision": "approve"})
    run(client)

    g3s = [a for a in client.get("/api/v1/approvals", params={"status": "pending"}).json() if a["gate"] == "G3"]
    assert sorted(a["risk"] for a in g3s) == ["R3", "R4"]
    outbox = Path(platform.data_dir) / "outbox"
    assert not outbox.exists()  # nothing executed before G3
    for a in g3s:
        r = client.post(f"/api/v1/approvals/{a['id']}/decision", json={"decision": "approve"}).json()
        if a["risk"] == "R4":
            assert r["status"] == "pending" and r["first_approved_at"]  # needs the second confirmation
            run(client)
            assert not (outbox / "delivered").exists()
            bad = client.post(f"/api/v1/approvals/{a['id']}/confirm", json={"subject_hash": "0" * 64})
            assert bad.status_code == 403
            ok = client.post(f"/api/v1/approvals/{a['id']}/confirm", json={"subject_hash": a["subject_hash"]})
            assert ok.json()["status"] == "approved"
    run(client)

    final = client.get(f"/api/v1/missions/{mid}").json()
    assert final["status"] == "completed", final
    assert sorted(e["status"] for e in final["external_actions"]) == ["succeeded", "succeeded"]
    assert len(list((outbox / "delivered").glob("*.json"))) == 1
    assert len(list((outbox / "drafts").glob("*.json"))) == 1
    assert any(a["kind"] == "mission_report" for a in final["artifacts"])
    assert client.get("/api/v1/audit/verify").json()["ok"] is True


def test_reject_g2_triggers_rework_with_owner_feedback(client):
    spec = {"deliverables": ["report"], "documents": [{"title": "Note", "text": "Le chiffre d'affaires du trimestre "
                                                       "a augmenté de 12 pour cent grâce aux nouveaux clients."}],
            "questions": ["Comment évolue le chiffre d'affaires ?"]}
    mid = client.post("/api/v1/missions", json={"title": "CA", "brief": "Analyser le chiffre d'affaires",
                                                "spec": spec}).json()["id"]
    run(client)
    client.post(f"/api/v1/approvals/{only_pending(client, 'G1')['id']}/decision", json={"decision": "approve"})
    run(client)
    g2 = only_pending(client, "G2")
    client.post(f"/api/v1/approvals/{g2['id']}/decision", json={"decision": "reject",
                                                                 "comment": "Ajouter une conclusion"})
    run(client)
    d = client.get(f"/api/v1/missions/{mid}").json()
    writing = [t for t in d["tasks"] if t["assigned_agent"] == "A4"]
    assert len(writing) == 2 and writing[1]["rework_count"] == 1
    report = [a for a in d["artifacts"] if a["kind"] == "document"]
    assert [a["version"] for a in report] == [1, 2]
    assert "Ajouter une conclusion" in client.get(f"/api/v1/artifacts/{report[1]['id']}/content").text
    assert only_pending(client, "G2")  # new G2 for the revised deliverable


def test_ui_pages_render(client):
    client.post("/api/v1/missions", json={"title": "UI", "brief": "Test de l'interface", "spec": {}})
    run(client)
    anon = client.__class__(client.app)
    assert "Jeton propriétaire" in anon.get("/").text
    anon.post("/login", data={"token": OWNER})
    page = anon.get("/").text
    assert "Approbations en attente (1)" in page and "Cybersecurity" in page
