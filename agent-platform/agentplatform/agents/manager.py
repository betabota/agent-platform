"""M1 — Manager / Orchestrateur: plan, external-action preparation, final report."""
from __future__ import annotations

import json
import uuid
from urllib.parse import urlparse

from sqlalchemy import select

from .. import orchestrator
from ..errors import AgentError
from ..models import Approval, Artifact, ExternalAction, Task
from ..tools import artifacts as store
from .base import BaseAgent

DELIVERABLES = {"report", "email", "content"}


def build_plan(brief: str, spec: dict) -> dict:
    deliverables = [d for d in (spec.get("deliverables") or ["report"]) if d in DELIVERABLES] or ["report"]
    questions = spec.get("questions") or [brief]
    sources = spec.get("sources") or {}
    urls = list(sources.get("urls") or [])
    domains = list(dict.fromkeys([*(sources.get("domains") or []),
                                  *[(urlparse(u).hostname or "") for u in urls]]))
    domains = [d for d in domains if d]
    web_search = bool(spec.get("web_search"))
    if web_search:
        domains = ["*"]
    criteria = spec.get("validation") or {}
    steps = [
        {"key": "research", "agent": "A2", "kind": "research", "title": "Recherche et collecte des sources",
         "depends_on": [], "payload": {"questions": questions, "urls": urls, "search": web_search,
                                       "documents": spec.get("documents") or []}},
        {"key": "analysis", "agent": "A3", "kind": "analysis", "title": "Analyse et synthèse",
         "depends_on": ["research"], "payload": {"questions": questions, "data": spec.get("data") or {}}},
    ]
    targets = []
    if "report" in deliverables or "email" in deliverables:
        steps.append({"key": "writing", "agent": "A4", "kind": "writing", "title": "Rédaction",
                      "depends_on": ["research", "analysis"],
                      "payload": {"deliverables": [d for d in deliverables if d in ("report", "email")],
                                  "audience": spec.get("audience", "direction"), "email": spec.get("email") or {},
                                  "required_sections": criteria.get("required_sections", [])}})
        targets.append("writing")
    if "content" in deliverables:
        steps.append({"key": "content", "agent": "A6", "kind": "content", "title": "Création de contenus",
                      "depends_on": ["analysis"],
                      "payload": {"formats": spec.get("content_formats") or ["linkedin_post", "presentation_outline"],
                                  "max_post_chars": criteria.get("max_post_chars", 1300)}})
        targets.append("content")
    steps.append({"key": "validation", "agent": "A5", "kind": "validate", "title": "Validation qualité",
                  "depends_on": targets, "payload": {"targets": targets, "criteria": criteria}})
    return {
        "version": 1, "deliverables": deliverables, "steps": steps,
        "external_read_scope": {"domains": domains, "open_web": web_search,
                                "max_requests": int((spec.get("budget") or {}).get("max_web_requests", 20)),
                                "purpose": "recherche documentaire de la mission"},
        "external_actions": spec.get("external_actions") or [],
    }


def plan_markdown(title: str, plan: dict) -> str:
    lines = [f"# Plan de mission — {title}", "", "## Étapes", "",
             "| # | Étape | Agent | Dépend de |", "|---|---|---|---|"]
    for i, st in enumerate(plan["steps"], 1):
        lines.append(f"| {i} | {st['title']} | {st['agent']} | {', '.join(st['depends_on']) or '—'} |")
    scope = plan["external_read_scope"]
    lines += ["", "## Périmètre de lecture externe (à approuver, G1)", "",
              ("- Recherche web ouverte : lecture seule (GET), adresses publiques uniquement, contenu analysé par A8"
               if scope.get("open_web") else
               f"- Domaines : {', '.join(scope['domains']) or 'aucun (pas de lecture web)'}"),
              f"- Requêtes maximum : {scope['max_requests']}", "", "## Actions externes envisagées (G3 au cas par cas)", ""]
    if plan["external_actions"]:
        for a in plan["external_actions"]:
            lines.append(f"- {a.get('integration')}.{a.get('action')} — contenu : {a.get('content_from', 'report')}")
    else:
        lines.append("- aucune")
    return "\n".join(lines) + "\n"


class ManagerAgent(BaseAgent):
    code = "M1"

    def run(self, ctx) -> dict:
        return getattr(self, f"_{ctx.task.kind}")(ctx)

    def _plan(self, ctx) -> dict:
        p = ctx.task.payload
        spec = dict(p.get("spec") or {})
        plan = build_plan(p.get("brief", ""), spec)
        if p.get("owner_feedback"):
            plan["owner_feedback"] = p["owner_feedback"]
        md = plan_markdown(ctx.mission.title, plan)
        if p.get("owner_feedback"):
            md += f"\n## Retour du propriétaire pris en compte\n\n> {p['owner_feedback']}\n"
        art = ctx.write_artifact("mission_plan", "plan", md, metadata={"plan": plan})
        return {"summary": f"Plan en {len(plan['steps'])} étapes", "plan": plan, "output_artifacts": [str(art.id)],
                "confidence": "high"}

    def _find_deliverable(self, ctx, content_from: str) -> tuple[Artifact, str]:
        kind = {"report": "document", "email": "email_draft", "content": "content_asset"}.get(content_from, content_from)
        for d in ctx.mission.spec.get("_approved_deliverables", []):
            if d["kind"] == kind:
                return ctx.read_artifact(d["artifact_id"])
        raise AgentError("dependency", "deliverable_missing", f"aucun livrable approuvé de type {kind}")

    def _prepare_external_actions(self, ctx) -> dict:
        ids = []
        for spec in ctx.task.payload.get("actions", []):
            art, text = self._find_deliverable(ctx, spec.get("content_from", "report"))
            params = dict(spec.get("params") or {})
            if art.kind == "email_draft":
                params.setdefault("subject", art.metadata_.get("subject", ctx.mission.title))
                params.setdefault("to", art.metadata_.get("to", ""))
            params.setdefault("title", ctx.mission.title)
            params.setdefault("subject", ctx.mission.title)
            params.setdefault("body", text)
            params["source_artifact"] = {"id": str(art.id), "sha256": art.sha256}
            ea = orchestrator.propose_external_action(ctx.s, ctx.mission, integration=spec["integration"],
                                                      action=spec["action"], params=params, proposed_by="M1")
            ids.append(str(ea.id))
        return {"summary": f"{len(ids)} action(s) externe(s) soumise(s) à approbation G3", "external_action_ids": ids}

    def _final_report(self, ctx) -> dict:
        s, m = ctx.s, ctx.mission
        tasks = s.execute(select(Task).where(Task.mission_id == m.id).order_by(Task.created_at)).scalars().all()
        aps = s.execute(select(Approval).where(Approval.mission_id == m.id).order_by(Approval.requested_at)).scalars().all()
        eas = s.execute(select(ExternalAction).where(ExternalAction.mission_id == m.id)).scalars().all()
        lines = [f"# Rapport de mission — {m.title}", "", "## Livrables approuvés (G2)", ""]
        for d in m.spec.get("_approved_deliverables", []):
            lines.append(f"- {d['name']} v{d['version']} ({d['kind']}) — sha256 `{d['sha256'][:12]}…`")
        lines += ["", "## Tâches", "", "| Agent | Étape | Statut | Tentatives |", "|---|---|---|---|"]
        for t in tasks:
            lines.append(f"| {t.assigned_agent} | {t.title} | {t.status} | {t.attempt} |")
        lines += ["", "## Approbations", "", "| Porte | Résumé | Décision |", "|---|---|---|"]
        for a in aps:
            lines.append(f"| {a.gate} | {a.summary} | {a.status} |")
        lines += ["", "## Actions externes", ""]
        lines += [f"- {e.integration}.{e.action} ({e.risk}) : **{e.status}**" for e in eas] or ["- aucune"]
        lines += ["", "## Consommation", "", f"- Requêtes web : {m.usage.get('web_requests', 0)}",
                  f"- Jetons LLM : {m.usage.get('llm_tokens', 0)}",
                  f"- Cycles de reprise automatiques : {m.usage.get('auto_reworks', 0)}"]
        art = ctx.write_artifact("mission_report", "rapport-de-mission", "\n".join(lines) + "\n",
                                 metadata={"external_actions": {str(e.id): e.status for e in eas}})
        return {"summary": "Mission terminée", "output_artifacts": [str(art.id)], "confidence": "high"}
