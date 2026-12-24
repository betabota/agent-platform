"""Adaptive M1 planning: owner feedback changes the plan structure, A7/checkpoints/scholarly research integrate."""
from test_e2e_api import only_pending, run

from agentplatform.agents.manager import build_plan, diff_plans
from agentplatform.tools.search import Reference, english_query, parse_crossref

BRIEF = "Étudier le marché des applications de suivi sportif au Maroc pour la direction."


def mission(client, brief=BRIEF, title="Mission", **spec):
    return client.post("/api/v1/missions", json={"title": title, "brief": brief, "spec": spec}).json()["id"]


def detail(client, mid):
    return client.get(f"/api/v1/missions/{mid}").json()


def keys(approval):
    return [st["key"] for st in approval["subject"]["steps"]]


def test_rejection_feedback_changes_plan_structure(client):
    mid = mission(client)
    run(client)
    g1 = only_pending(client, "G1")
    assert keys(g1) == ["research", "analysis", "writing", "validation"]
    assert g1["subject"]["revision"] is None
    client.post(f"/api/v1/approvals/{g1['id']}/decision", json={
        "decision": "reject", "comment": "Ajoute le développement d'un prototype et des tests d'évaluation, avec A7."})
    run(client)
    g1b = only_pending(client, "G1")
    assert keys(g1b) == ["research", "analysis", "design", "implementation", "evaluation", "writing", "validation"]
    steps = {st["key"]: st for st in g1b["subject"]["steps"]}
    assert steps["implementation"]["agent"] == "A7" and steps["implementation"]["kind"] == "implement"
    assert set(steps["validation"]["payload"]["targets"]) == {"design", "implementation", "writing"}
    assert steps["writing"]["payload"]["required_sections"]  # no longer empty
    rev = g1b["subject"]["revision"]
    assert any("Étape ajoutée" in c and "A7" in c for c in rev["changes"])
    assert g1b["subject"]["plan_hash"] != g1["subject"]["plan_hash"]
    assert detail(client, mid)["status"] == "awaiting_approval"


def test_unchanged_plan_is_not_resubmitted(client):
    mid = mission(client)
    run(client)
    g1 = only_pending(client, "G1")
    client.post(f"/api/v1/approvals/{g1['id']}/decision", json={"decision": "reject", "comment": "Pas convaincu."})
    run(client)
    assert not [a for a in client.get("/api/v1/approvals", params={"status": "pending"}).json()]
    blocked = [t for t in detail(client, mid)["tasks"] if t["status"] == "blocked"]
    assert len(blocked) == 1 and "identique" in blocked[0]["payload"]["question"]
    client.post(f"/api/v1/tasks/{blocked[0]['id']}/answer",
                json={"answer": "Ajoute des points de contrôle avec validation humaine entre les phases."})
    run(client)
    g1b = only_pending(client, "G1")
    assert "checkpoint_research" in keys(g1b)
    client.post(f"/api/v1/approvals/{g1b['id']}/decision", json={"decision": "reject", "comment": "Bof."})
    run(client)
    blocked = [t for t in detail(client, mid)["tasks"] if t["status"] == "blocked"]
    client.post(f"/api/v1/tasks/{blocked[0]['id']}/answer", json={"answer": "Relancer le même plan."})
    run(client)
    assert "resoumis" in only_pending(client, "G1")["subject"]["revision"]["changes"][0]


def test_research_scope_separates_domains_and_search():
    spec = {"sources": {"urls": ["https://scholar.google.com/", "https://opencv.org/doc/page"]},
            "questions": ["Quelle est la fiabilité de MediaPipe pour estimer les angles articulaires ?"]}
    plan = build_plan("Mémoire de master : état de l'art scientifique", spec)
    scope = plan["external_read_scope"]
    research = plan["steps"][0]["payload"]
    assert scope["search"] == {"enabled": True, "backends": ["web", "scholarly"]}
    assert {"scholar.google.com", "opencv.org", "api.crossref.org"} <= set(scope["domains"])
    assert research["urls"] == ["https://opencv.org/doc/page"] and research["scholarly"] is True
    assert any("page d'accueil" in n for n in scope["notes"])
    plain = build_plan("Note interne", {"sources": {"urls": ["https://exemple.fr/a"]}})
    assert plain["external_read_scope"]["search"]["enabled"] is False and plain["steps"][0]["payload"]["search"] is False
    assert diff_plans(plain, plain) == []


def test_crossref_parsing_and_query():
    payload = ('{"message":{"items":[{"DOI":"10.1/x","title":["Pose <i>estimation</i>"],"author":[{"given":"A",'
               '"family":"B"}],"issued":{"date-parts":[[2023]]},"container-title":["J"],"abstract":"<jats:p>Abs.</jats:p>",'
               '"is-referenced-by-count":4,"type":"journal-article"},{"title":["sans DOI"]}]}}')
    refs = parse_crossref(payload)
    assert len(refs) == 1 and refs[0].url == "https://doi.org/10.1/x" and refs[0].title == "Pose estimation"
    assert "B (2023)" in refs[0].citation()
    q = english_query("Dans quelle mesure MediaPipe Pose permet-il d'estimer les angles articulaires en rééducation ?")
    assert "joint angles" in q and "rehabilitation" in q and "MediaPipe Pose" in q


ACADEMIC = """CONTEXTE : projet de fin d'études (PFE) de Master 2.

PROBLÉMATIQUE : comment la vision par ordinateur améliore-t-elle le suivi de la rééducation ?

OBJECTIF : concevoir et développer un prototype fonctionnel, puis l'évaluer par des tests expérimentaux.

Le système devra notamment permettre :
- La détection des articulations et des points corporels.
- Le calcul des angles articulaires.
- Le suivi des répétitions.

Technologies : Python, MediaPipe, OpenCV, Streamlit. Prévoir une validation humaine entre les phases."""

CODE = "def angle(a, b, c):\n    import math\n    return round(abs(math.degrees(math.atan2(c[1]-b[1], c[0]-b[0]) - math.atan2(a[1]-b[1], a[0]-b[0]))), 1)\n"
TESTS = "def test_right_angle():\n    assert angle((1, 0), (0, 0), (0, 1)) == 90.0\n\ndef test_flat():\n    assert angle((1, 0), (0, 0), (-1, 0)) == 180.0\n"


def test_academic_mission_full_workflow(client, websrv, monkeypatch):
    calls = []

    def fake_scholarly(ctx, query, n=5):
        ctx.web_fetch(f"{websrv}/ventes")  # policy-checked, counted request
        calls.append(query)
        i = len(calls)
        return [Reference(f"Pose estimation study {i}-{k}", ["Ana Doe", "Bo Roe"], 2020 + k, "Sensors",
                          f"10.9999/test.{i}.{k}", f"https://doi.org/10.9999/test.{i}.{k}",
                          "Camera-based pose estimation measures joint angles during rehabilitation exercises reliably. "
                          "Results show good agreement with goniometry.", 10 * k, "journal-article") for k in range(3)]

    monkeypatch.setattr("agentplatform.agents.research.scholarly_search", fake_scholarly)
    monkeypatch.setattr("agentplatform.agents.research.search", lambda ctx, q, n=5: [])
    mid = mission(client, ACADEMIC, "PFE RehaMotion", deliverables=["report"],
                  questions=["Quelle est la fiabilité de l'estimation de pose pour mesurer les angles articulaires ?",
                             "Quelles sont les limites de la vision par ordinateur en rééducation ?"],
                  data={"erreur_angle_deg": [4.2, 3.8, 3.1]},
                  implementation={"code": CODE, "tests": TESTS},
                  sources={"urls": [f"{websrv}/ventes"]}, validation={"min_report_words": 300})
    run(client)
    g1 = only_pending(client, "G1")
    assert keys(g1) == ["research", "analysis", "checkpoint_research", "design", "implementation", "evaluation",
                        "checkpoint_build", "writing", "content", "validation"]
    client.post(f"/api/v1/approvals/{g1['id']}/decision", json={"decision": "approve"})
    for _ in range(2):  # two owner checkpoints
        run(client)
        blocked = [t for t in detail(client, mid)["tasks"] if t["status"] == "blocked"]
        assert len(blocked) == 1 and blocked[0]["assigned_agent"] == "M1"
        client.post(f"/api/v1/tasks/{blocked[0]['id']}/answer", json={"answer": "OK"})
    run(client)
    d = detail(client, mid)
    tasks = {t["step_key"]: t for t in d["tasks"]}
    assert tasks["implementation"]["assigned_agent"] == "A7" and "2/2" in tasks["implementation"]["result"]["summary"]
    assert tasks["validation"]["result"]["verdict"] == "approved", tasks["validation"]["result"]
    g2 = only_pending(client, "G2")
    names = {x["name"] for x in g2["subject"]["deliverables"]}
    assert {"conception", "dossier-implementation", "memoire", "plan-presentation"} <= names
    memo = next(a for a in d["artifacts"] if a["name"] == "memoire")
    text = client.get(f"/api/v1/artifacts/{memo['id']}/content").text
    for sec in ["## État de l'art", "## Implémentation du prototype", "## Résultats et discussion", "## Sources et références"]:
        assert sec in text
    assert "10.9999/test.1.0" in text and "2/2" in text and d["usage"]["web_requests"] == len(calls) + 1
    assert "## Résultats et discussion" in text and "erreur_angle_deg" in text


def test_replan_after_g1_approval(client):
    mid = mission(client)
    run(client)
    g1 = only_pending(client, "G1")
    client.post(f"/api/v1/approvals/{g1['id']}/decision", json={"decision": "approve"})
    run(client)
    assert only_pending(client, "G2")
    r = client.post(f"/api/v1/missions/{mid}/replan", json={"answer": "Ajouter une phase de tests et d'évaluation."})
    assert r.status_code == 200
    assert not [a for a in client.get("/api/v1/approvals", params={"status": "pending"}).json() if a["gate"] == "G2"]
    run(client)
    g1b = only_pending(client, "G1")
    assert "evaluation" in keys(g1b) and any("evaluation" in c for c in g1b["subject"]["revision"]["changes"])
    assert detail(client, mid)["external_read_scope"] == {}
    client.post(f"/api/v1/approvals/{g1b['id']}/decision", json={"decision": "approve"})
    run(client)
    research = [t for t in detail(client, mid)["tasks"] if t["step_key"] == "research"]
    assert len(research) == 2 and all(t["status"] == "succeeded" for t in research)  # new round, no reuse
    assert only_pending(client, "G2")
