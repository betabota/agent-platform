"""Open web search (G1-gated), owner UI flow and safe Markdown rendering."""
from conftest import OWNER
from test_e2e_api import only_pending, run

from agentplatform.tools.search import Hit, parse_wikipedia


def test_parse_wikipedia():
    payload = ('{"query":{"search":[{"title":"Commerce électronique","snippet":"Le <span class=\\"searchmatch\\">'
               'commerce</span> en ligne"}]}}')
    hits = parse_wikipedia(payload, "fr")
    assert hits[0].url == "https://fr.wikipedia.org/wiki/Commerce_%C3%A9lectronique"
    assert hits[0].snippet == "Le commerce en ligne"


def test_open_web_search_requires_g1(client, websrv, monkeypatch):
    calls = []

    def fake_search(ctx, query, n=5):
        ctx.web_fetch(f"{websrv}/ventes")  # the search request itself goes through policy-checked egress
        calls.append(query)
        return [Hit("Ventes", f"{websrv}/ventes", "")]

    monkeypatch.setattr("agentplatform.agents.research.search", fake_search)
    m = client.post("/api/v1/missions", json={"title": "Web", "brief": "Ventes en ligne", "spec": {
        "web_search": True, "questions": ["Comment évoluent les ventes en ligne ?"]}}).json()
    run(client)
    assert not calls
    g1 = only_pending(client, "G1")
    assert g1["subject"]["external_read_scope"]["open_web"] is True
    client.post(f"/api/v1/approvals/{g1['id']}/decision", json={"decision": "approve"})
    run(client)
    assert calls == ["Comment évoluent les ventes en ligne ?"]
    d = client.get(f"/api/v1/missions/{m['id']}").json()
    assert any(a["kind"] == "source_capture" for a in d["artifacts"])
    assert d["usage"]["web_requests"] == 2


def test_search_module_respects_policy_without_g1(client, platform):
    from agentplatform import db
    from agentplatform.errors import PolicyViolation
    from agentplatform.models import Mission

    m = client.post("/api/v1/missions", json={"title": "x", "brief": "y", "spec": {"web_search": True}}).json()
    with db.session_scope() as s:
        mission = s.get(Mission, __import__("uuid").UUID(m["id"]))
        from agentplatform.policy import PolicyEngine

        try:
            PolicyEngine(s).check("A2", "web.fetch", mission=mission, url="https://fr.wikipedia.org/w/api.php")
            raise AssertionError("fetch allowed before G1")
        except PolicyViolation:
            pass


def test_render_md_is_safe():
    from agentplatform.api.app import render_md

    out = str(render_md("# Titre\n\n<script>alert(1)</script>\n\n[x](javascript:alert(1)) [ok](https://a.example)\n\n> cité"))
    assert "<h1>Titre</h1>" in out and "<script>" not in out and "javascript:" not in out
    assert 'href="https://a.example"' in out and "<blockquote>" in out


def test_ui_mission_flow(client):
    anon = client.__class__(client.app)
    anon.post("/login", data={"token": OWNER})
    r = anon.post("/ui/missions", data={"title": "UI flow", "brief": "Analyser les ventes",
                                        "documents": "Les ventes ont progressé de 18 % en 2025.",
                                        "deliverables": ["report", "content"]}, follow_redirects=False)
    assert r.status_code == 303
    here = r.headers["location"]
    run(client)
    page = anon.get(here).text
    assert "Ton intervention est requise" in page and "G1" in page
    g1 = only_pending(client, "G1")
    r = anon.post(f"/ui/approvals/{g1['id']}", data={"action": "approve", "next": here}, follow_redirects=False)
    assert r.headers["location"] == here
    run(client)
    g2 = only_pending(client, "G2")
    anon.post(f"/ui/approvals/{g2['id']}", data={"action": "approve", "next": "//evil.example"}, follow_redirects=False)
    run(client)
    page = anon.get(here).text
    assert 'class="doc"' in page and "<h1>" in page and "completed" in page
