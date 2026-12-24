"""M1 — Manager / Orchestrateur: plan, external-action preparation, final report."""
from __future__ import annotations

import json
import re
import uuid
from urllib.parse import urlparse

from sqlalchemy import select

from .. import orchestrator
from ..config import get_settings
from ..errors import AgentError, NeedsInput
from ..models import Approval, Artifact, ExternalAction, Task
from ..tools import artifacts as store
from .base import BaseAgent

DELIVERABLES = {"report", "email", "content"}

# Mission directives: detected in the brief/spec (initial plan) and in every owner feedback (revisions).
# Each directive changes the plan structure; nothing is keyed on a particular mission.
DIRECTIVES: list[tuple[str, str, str]] = [
    ("academic", r"\bpfe\b|m[ée]moire|\bmaster\b|th[èe]se|doctora|\bjury\b|universitaire|acad[ée]mique",
     "structure académique (mémoire, sections obligatoires, références vérifiables)"),
    ("web_search", r"activer (la |les )?(recherche|capacit)|recherche (web|documentaire|bibliographique)|sources web|"
                   r"consultation des (sources|publications)|recherche .{0,20}activ|acc[èe]s (au )?web",
     "recherche documentaire externe activée"),
    ("scholarly", r"scientifique|bibliograph|\bdoi\b|pubmed|scholar|ieee|sciencedirect|springer|[ée]tat de l.art|"
                  r"revue de (la )?litt[ée]rature|publications|r[ée]f[ée]rences",
     "recherche de publications scientifiques (références avec DOI)"),
    ("implementation", r"prototype|d[ée]velopp|impl[ée]ment|r[ée]alisation technique|ex[ée]cution technique|"
                       r"conception technique|\bcode\b|logiciel",
     "phase de conception et d'implémentation (A4 + A7)"),
    ("testing", r"\btests?\b|exp[ée]riment|[ée]valuation|performances?|fiabilit[ée]|protocole",
     "phase de tests et d'évaluation (A3)"),
    ("execution_agent", r"\bA7\b|agent .{0,5}execution", "intégration explicite de A7"),
    ("validation", r"\bA5\b|crit[èe]res? (de validation|de qualit|mesurables|d.[ée]valuation)|validation scientifique",
     "critères de validation mesurables renforcés"),
    ("checkpoints", r"validation humaine|points? de contr[ôo]le|entre les (grandes )?phases|avant les [ée]tapes critiques",
     "points de contrôle humains entre les phases"),
    ("needs", r"[ée]tude des besoins|besoins (fonctionnels|professionnels)|attentes|contexte .{0,30}(marocain|local|march)",
     "étude des besoins et du contexte"),
    ("discussion", r"analyse critique|limites|perspectives|discussion", "analyse critique, limites et perspectives"),
]
HOMEPAGE_NOTE = "page d'accueil : utilisée comme autorisation de domaine, pas comme source à lire"
SEARCH_API_DOMAINS = {"scholarly": "api.crossref.org"}

ACADEMIC_SECTIONS = [
    ("Résumé", "summary"), ("Introduction générale", "context"), ("Problématique et objectifs", "problem"),
    ("État de l'art", "literature"), ("Analyse de l'état de l'art et lacunes", "sota_analysis"),
    ("Méthodologie", "methodology"), ("Conception et architecture technique", "architecture"),
    ("Implémentation du prototype", "implementation"), ("Tests et évaluation expérimentale", "tests"),
    ("Résultats et discussion", "results"), ("Limites et perspectives", "limits"),
    ("Conclusion générale", "conclusion"), ("Sources et références", "references"),
]
DESIGN_SECTIONS = [
    ("Problématique et objectifs", "problem"), ("Exigences fonctionnelles", "requirements"),
    ("Méthodologie", "methodology"), ("Architecture technique", "architecture"),
    ("Protocole de tests et d'évaluation", "test_protocol"), ("Critères de réussite", "success_criteria"),
]


def _match(text: str) -> dict[str, str]:
    out = {}
    for key, pattern, _ in DIRECTIVES:
        m = re.search(pattern, text, flags=re.I)
        if m:
            start = max(0, m.start() - 40)
            out[key] = text[start:m.end() + 40].replace("\n", " ").strip()
    return out


def mission_profile(brief: str, spec: dict, feedback: list[str]) -> dict:
    """Which capabilities the mission needs, and why (source = brief/spec or refusal n°k)."""
    reasons: dict[str, str] = {}
    for key, excerpt in _match(brief).items():
        reasons[key] = f"brief : « {excerpt} »"
    for i, fb in enumerate(feedback, 1):
        for key, excerpt in _match(fb).items():
            reasons.setdefault(key, f"retour n°{i} : « {excerpt} »")
    if spec.get("web_search"):
        reasons.setdefault("web_search", "case « Recherche web ouverte » cochée")
    for key in ("implementation", "testing", "checkpoints"):
        if spec.get(key):
            reasons.setdefault(key, f"spec.{key}")
    if "academic" in reasons:
        reasons.setdefault("scholarly", reasons["academic"])
        reasons.setdefault("validation", reasons["academic"])
    if "execution_agent" in reasons:
        reasons.setdefault("implementation", reasons["execution_agent"])
    if "scholarly" in reasons:
        reasons.setdefault("web_search", reasons["scholarly"])
    return reasons


def _step(key, agent, kind, title, depends_on, payload, *, objective, expected_output, completion):
    return {"key": key, "agent": agent, "kind": kind, "title": title, "depends_on": depends_on,
            "objective": objective, "expected_output": expected_output, "completion_criteria": completion,
            "payload": {**payload, "objective": objective, "completion_criteria": completion}}


def build_plan(brief: str, spec: dict, feedback: list[str] | None = None) -> dict:
    feedback = feedback or []
    prof = mission_profile(brief, spec, feedback)
    academic, scholarly = "academic" in prof, "scholarly" in prof
    web_search = "web_search" in prof
    open_web = bool(spec.get("web_search"))
    impl, testing, checkpoints = "implementation" in prof, "testing" in prof, "checkpoints" in prof
    deliverables = [d for d in (spec.get("deliverables") or ["report"]) if d in DELIVERABLES] or ["report"]
    if academic and "content" not in deliverables:
        deliverables.append("content")
    questions = spec.get("questions") or [brief]
    sources = spec.get("sources") or {}
    urls, notes = [], []
    domains = list(sources.get("domains") or [])
    for u in sources.get("urls") or []:
        parsed = urlparse(u)
        if parsed.hostname:
            domains.append(parsed.hostname)
        if parsed.path in ("", "/") and not parsed.query:
            notes.append(f"{u} : {HOMEPAGE_NOTE}")
        else:
            urls.append(u)
    search_backends = []
    if web_search:
        search_backends.append("web")
        if get_settings().search_backend == "wikipedia":
            domains.append(f"{get_settings().search_lang}.wikipedia.org")
        elif get_settings().search_backend == "brave":
            domains.append("api.search.brave.com")
    if scholarly:
        search_backends.append("scholarly")
        domains.append(SEARCH_API_DOMAINS["scholarly"])
    domains = list(dict.fromkeys(d for d in domains if d))
    if open_web:
        domains = ["*"]
    criteria = dict(spec.get("validation") or {})
    per_q = get_settings().search_results_per_question
    max_requests = int((spec.get("budget") or {}).get("max_web_requests") or max(
        20, len(urls) + len(questions) * ((1 + per_q) * ("web" in search_backends) + 2 * scholarly) + 5))

    steps = [_step("research", "A2", "research", "Recherche documentaire" + (" et revue de littérature" if scholarly else ""),
                   [], {"questions": questions, "urls": urls, "search": "web" in search_backends,
                        "scholarly": scholarly, "search_terms": spec.get("search_terms") or [],
                        "documents": spec.get("documents") or []},
                   objective="Collecter des sources vérifiables pour chaque question",
                   expected_output="research_dossier (sources [S#], extraits, références DOI)",
                   completion=[f"au moins {3 if not scholarly else 5} sources exploitables",
                               "chaque source tracée (URL ou DOI)", "contenu externe analysé (injection)"])]
    steps.append(_step("analysis", "A3", "analysis", "Analyse de l'état de l'art et définition du problème" if scholarly
                       else "Analyse et synthèse", ["research"],
                       {"questions": questions, "data": spec.get("data") or {},
                        "focus": "state_of_the_art" if scholarly else "synthesis"},
                       objective="Synthétiser les sources, chiffrer, identifier les lacunes",
                       expected_output="analysis (constats, indicateurs, lacunes, niveau de confiance)",
                       completion=["calculs exécutés en bac à sable", "lacunes par question identifiées"]))
    after_analysis = ["analysis"]
    if checkpoints:
        steps.append(_step("checkpoint_research", "M1", "checkpoint", "Point de contrôle : recherche et problématique",
                           ["research", "analysis"], {"phase": "recherche et analyse"},
                           objective="Faire valider la phase de recherche par le propriétaire",
                           expected_output="décision du propriétaire", completion=["réponse du propriétaire reçue"]))
        after_analysis = ["analysis", "checkpoint_research"]
    req = spec.get("requirements") or []
    build_steps: list[str] = []
    if impl:
        steps.append(_step("design", "A4", "writing", "Méthodologie et conception technique", ["research", *after_analysis],
                           {"deliverables": ["report"], "doc_name": "conception", "requirements": req,
                            "sections": [{"title": t, "source": src} for t, src in DESIGN_SECTIONS]},
                           objective="Définir exigences, architecture et protocole de tests",
                           expected_output="document « conception »",
                           completion=[f"sections : {', '.join(t for t, _ in DESIGN_SECTIONS)}"]))
        steps.append(_step("implementation", "A7", "implement", "Implémentation et exécution technique",
                           ["design", "analysis"],
                           {"requirements": req, "implementation": spec.get("implementation") or {}},
                           objective="Produire le dossier d'implémentation et exécuter le code fourni en bac à sable",
                           expected_output="implementation_package (exigences, critères d'acceptation, tests exécutés)",
                           completion=["chaque exigence a un critère d'acceptation",
                                       "résultats de tests issus d'une exécution réelle uniquement"]))
        build_steps.append("implementation")
    if testing:
        deps = ["analysis", *(["implementation"] if impl else [])]
        steps.append(_step("evaluation", "A3", "analysis", "Tests et évaluation expérimentale", deps,
                           {"questions": questions, "data": spec.get("data") or {}, "focus": "evaluation"},
                           objective="Évaluer le prototype et les mesures sur des données réelles",
                           expected_output="analysis (résultats mesurés ou absence explicite de données)",
                           completion=["aucun résultat sans donnée réelle", "indicateurs recalculables"]))
        build_steps.append("evaluation")
    if checkpoints and build_steps:
        steps.append(_step("checkpoint_build", "M1", "checkpoint", "Point de contrôle : implémentation et évaluation",
                           build_steps, {"phase": "implémentation et évaluation"},
                           objective="Faire valider la phase technique par le propriétaire",
                           expected_output="décision du propriétaire", completion=["réponse du propriétaire reçue"]))
        build_steps = [*build_steps, "checkpoint_build"]
    targets = []
    sectioned = academic or impl or testing
    sections = [(t, src) for t, src in ACADEMIC_SECTIONS
                if (src != "implementation" or impl) and (src not in ("tests", "results") or testing or academic)
                and (src != "sota_analysis" or scholarly) and (src != "architecture" or impl or academic)]
    if "needs" in prof:
        sections.insert(3, ("Étude des besoins et du contexte", "needs"))
    if "report" in deliverables or "email" in deliverables:
        wdeps = ["research", *after_analysis, *(["design"] if impl else []), *build_steps]
        payload = {"deliverables": [d for d in deliverables if d in ("report", "email")],
                   "audience": spec.get("audience", "jury" if academic else "direction"), "email": spec.get("email") or {},
                   "required_sections": criteria.get("required_sections", [])}
        if sectioned:
            payload |= {"doc_name": "memoire" if academic else "rapport",
                        "sections": [{"title": t, "source": src} for t, src in sections],
                        "required_sections": [t for t, _ in sections]}
        steps.append(_step("writing", "A4", "writing", "Rédaction du mémoire" if academic else "Rédaction", wdeps, payload,
                           objective="Rédiger le livrable principal à partir des résultats des agents",
                           expected_output="document " + ("« memoire »" if academic else "« rapport »"),
                           completion=[f"{len(payload['required_sections']) or 'toutes les'} sections obligatoires",
                                       "citations [S#] toutes valides"]))
        targets.append("writing")
    if impl:
        targets = ["design", "implementation", *targets]
    if "content" in deliverables:
        steps.append(_step("content", "A6", "content", "Supports de présentation" + (" (soutenance)" if academic else ""),
                           ["analysis", *(["evaluation"] if testing else [])],
                           {"formats": spec.get("content_formats") or (["presentation_outline"] if academic else
                                                                       ["linkedin_post", "presentation_outline"]),
                            "max_post_chars": criteria.get("max_post_chars", 1300)},
                           objective="Préparer les supports de diffusion", expected_output="content_asset",
                           completion=["longueurs respectées"]))
        targets.append("content")
    if sectioned:
        criteria.setdefault("sections_by_document", {})
        if impl:
            criteria["sections_by_document"].setdefault("conception", [t for t, _ in DESIGN_SECTIONS])
        criteria["sections_by_document"].setdefault("memoire" if academic else "rapport", [t for t, _ in sections])
    if "validation" in prof or academic:
        criteria.setdefault("min_sources", 5)
        criteria.setdefault("min_report_words", 1200 if academic else 400)
        criteria.setdefault("results_grounded", True)
    if scholarly:
        criteria.setdefault("min_doi_references", 5)
    if impl:
        criteria.setdefault("requirements_have_acceptance", True)
    steps.append(_step("validation", "A5", "validate", "Validation qualité", targets, {"targets": targets, "criteria": criteria},
                       objective="Contrôler indépendamment chaque livrable",
                       expected_output="validation_report (verdict, contrôles)",
                       completion=[f"{k} = {v}" for k, v in criteria.items() if k != "sections_by_document"]
                       + ["sections obligatoires présentes"]))
    return {
        "version": 2, "deliverables": deliverables, "steps": steps,
        "profile": {k: prof[k] for k in sorted(prof)},
        "external_read_scope": {"domains": domains, "open_web": open_web,
                                "search": {"enabled": bool(search_backends), "backends": search_backends},
                                "max_requests": max_requests, "purpose": "recherche documentaire de la mission",
                                "notes": notes},
        "external_actions": spec.get("external_actions") or [],
    }


def _structure(plan: dict) -> dict:
    return {st["key"]: st for st in plan.get("steps", [])}


def diff_plans(old: dict | None, new: dict) -> list[str]:
    """Human-readable structural differences (a different hash alone is never a revision)."""
    if not old:
        return []
    out = []
    o, n = _structure(old), _structure(new)
    for k in n.keys() - o.keys():
        out.append(f"Étape ajoutée : {n[k]['title']} ({n[k]['agent']})")
    for k in o.keys() - n.keys():
        out.append(f"Étape retirée : {o[k]['title']} ({o[k]['agent']})")
    for k in n.keys() & o.keys():
        a, b = o[k], n[k]
        if a.get("agent") != b.get("agent") or a.get("kind") != b.get("kind"):
            out.append(f"Étape {k} : agent {a.get('agent')} → {b.get('agent')}")
        if sorted(a.get("depends_on", [])) != sorted(b.get("depends_on", [])):
            out.append(f"Étape {k} : dépendances {a.get('depends_on')} → {b.get('depends_on')}")
        pa, pb = a.get("payload", {}), b.get("payload", {})
        for field in sorted(set(pa) | set(pb)):
            if field in ("objective", "completion_criteria"):
                continue
            if (pa.get(field) or None) != (pb.get(field) or None):
                va, vb = pa.get(field), pb.get(field)
                if isinstance(va, (list, dict)) or isinstance(vb, (list, dict)):
                    la = len(va or []) if not isinstance(va, bool) else va
                    lb = len(vb or []) if not isinstance(vb, bool) else vb
                    out.append(f"Étape {k} : {field} modifié ({la} → {lb} élément(s))")
                else:
                    out.append(f"Étape {k} : {field} {va!r} → {vb!r}")
    so, sn = old.get("external_read_scope", {}), new.get("external_read_scope", {})
    for field in ("domains", "search", "open_web", "max_requests"):
        if (so.get(field) or None) != (sn.get(field) or None):
            out.append(f"Périmètre externe : {field} {so.get(field)!r} → {sn.get(field)!r}")
    return out


def plan_markdown(title: str, plan: dict) -> str:
    lines = [f"# Plan de mission — {title}", ""]
    rev = plan.get("revision")
    if rev:
        lines += [f"## Révision n°{rev['number']} — ce qui a changé et pourquoi", ""]
        lines += [f"- {c}" for c in rev["changes"]] or ["- aucun changement structurel"]
        if rev.get("unmet"):
            lines += ["", "### Demandes non satisfaites ou partiellement satisfaites", ""] + [f"- {u}" for u in rev["unmet"]]
        lines.append("")
    if plan.get("profile"):
        lines += ["## Besoins détectés", ""]
        lines += [f"- **{dict((k, d) for k, _, d in DIRECTIVES).get(k, k)}** — {why}" for k, why in plan["profile"].items()]
        lines.append("")
    lines += ["## Étapes", "", "| # | Étape | Agent | Dépend de | Livrable attendu | Critères d'achèvement |",
              "|---|---|---|---|---|---|"]
    for i, st in enumerate(plan["steps"], 1):
        lines.append(f"| {i} | {st['title']} | {st['agent']} | {', '.join(st['depends_on']) or '—'} | "
                     f"{st.get('expected_output', '')} | {'; '.join(st.get('completion_criteria', []))} |")
    w = next((st for st in plan["steps"] if st["key"] == "writing"), None)
    if w and w["payload"].get("sections"):
        lines += ["", "## Sections obligatoires du livrable principal", ""]
        lines += [f"{i}. {sec['title']}" for i, sec in enumerate(w["payload"]["sections"], 1)]
    v = next((st for st in plan["steps"] if st["agent"] == "A5"), None)
    if v:
        crit = {k: val for k, val in v["payload"].get("criteria", {}).items() if k != "sections_by_document"}
        lines += ["", "## Critères de validation (A5)", ""] + ([f"- {k} : {val}" for k, val in crit.items()]
                                                               or ["- contrôles de base (citations, secrets, injections)"])
    scope = plan["external_read_scope"]
    search = scope.get("search") or {}
    lines += ["", "## Périmètre de lecture externe (à approuver, G1)", "",
              ("- Recherche web ouverte : lecture seule (GET), adresses publiques uniquement, contenu analysé par A8"
               if scope.get("open_web") else
               f"- Domaines autorisés : {', '.join(scope['domains']) or 'aucun (pas de lecture web)'}"),
              f"- Recherche active : {', '.join(search.get('backends', [])) or 'non'}",
              f"- Requêtes maximum : {scope['max_requests']}"]
    lines += [f"- {n}" for n in scope.get("notes", [])]
    lines += ["", "## Actions externes envisagées (G3 au cas par cas)", ""]
    if plan["external_actions"]:
        for a in plan["external_actions"]:
            lines.append(f"- {a.get('integration')}.{a.get('action')} — contenu : {a.get('content_from', 'report')}")
    else:
        lines.append("- aucune")
    return "\n".join(lines) + "\n"


UNMET_RULES = [
    (r"google scholar|scholar\.google", "Google Scholar n'offre pas d'API publique : les publications sont recherchées "
                                         "via Crossref, qui indexe IEEE, Elsevier/ScienceDirect, Springer, Frontiers…"),
    (r"pubmed|ieee xplore|sciencedirect|springer", "Les portails éditeurs ne sont pas interrogés directement (accès "
                                                  "payant ou anti-robots) : références obtenues via Crossref avec DOI."),
    (r"prototype fonctionnel|d[ée]velopp", "Sans fournisseur LLM configuré, A7 ne rédige pas le code du prototype : il "
                                           "produit le dossier d'implémentation et exécute en bac à sable le code fourni "
                                           "(spec.implementation)."),
    (r"r[ée]sultats? exp[ée]rimenta|donn[ée]es r[ée]elles", "Aucun résultat expérimental n'est produit sans données "
                                                           "réelles fournies (spec.data ou code exécutable)."),
]


def unmet_requests(feedback: list[str]) -> list[str]:
    text = " ".join(feedback)
    return [msg for pattern, msg in UNMET_RULES if re.search(pattern, text, flags=re.I)]


class ManagerAgent(BaseAgent):
    code = "M1"

    def run(self, ctx) -> dict:
        return getattr(self, f"_{ctx.task.kind}")(ctx)

    def _plan(self, ctx) -> dict:
        p = ctx.task.payload
        spec = dict(p.get("spec") or {})
        history = [h["comment"] for h in p.get("feedback_history", []) if h.get("comment")]
        history += [a["answer"] for a in p.get("answers", []) if a.get("answer")]
        if p.get("owner_feedback") and p["owner_feedback"] not in history:
            history.append(p["owner_feedback"])
        plan = build_plan(p.get("brief", ""), spec, history)
        previous = p.get("previous_plan")
        if previous:
            changes = diff_plans(previous, plan)
            last_answer = (p.get("answers") or [{}])[-1].get("answer", "")
            if not changes and re.search(r"m[êe]me plan|relancer|resoumettre|confirm", last_answer, re.I):
                changes = ["Plan inchangé, resoumis à la demande explicite du propriétaire"]
            if not changes:
                recognized = ", ".join(plan["profile"]) or "aucun"
                raise NeedsInput(
                    "Le plan révisé serait identique au plan refusé : je ne le soumets pas une seconde fois. "
                    f"Besoins déjà pris en compte : {recognized}. Précise quelle étape, quel agent ou quel critère "
                    "doit changer (ex. « ajouter des tests », « activer la recherche », « points de contrôle »), "
                    "ou réponds « relancer le même plan » pour le resoumettre tel quel.")
            plan["revision"] = {"number": len(p.get("feedback_history", [])) or 1, "changes": changes,
                                "unmet": unmet_requests(history), "feedback": history[-1] if history else ""}
        md = plan_markdown(ctx.mission.title, plan)
        art = ctx.write_artifact("mission_plan", "plan", md, metadata={"plan": plan})
        summary = f"Plan en {len(plan['steps'])} étapes"
        if plan.get("revision"):
            summary += f" — révision : {len(plan['revision']['changes'])} changement(s)"
        return {"summary": summary, "plan": plan, "output_artifacts": [str(art.id)], "confidence": "high"}

    def _checkpoint(self, ctx) -> dict:
        p = ctx.task.payload
        answers = p.get("answers", [])
        if not answers:
            produced = [f"{inp['step']} ({inp['agent']}) : {inp.get('summary', '')}" for inp in p.get("inputs", [])]
            raise NeedsInput(f"Point de contrôle « {p.get('phase', 'phase')} ». Résultats : " + " | ".join(produced)
                             + ". Réponds « OK » (avec tes consignes éventuelles) pour continuer, "
                               "ou « non : motif » pour arrêter cette phase.")
        last = answers[-1]["answer"].strip()
        if re.match(r"(non|refus|rejet|stop)\b", last, flags=re.I):
            raise AgentError("permanent", "checkpoint_refused", f"phase refusée par le propriétaire : {last}",
                             retryable=False)
        return {"summary": f"Phase « {p.get('phase')} » validée par le propriétaire : {last}", "confidence": "high",
                "owner_guidance": last}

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
