"""A4 — Writing: report and e-mail drafts. Never sends anything."""
from __future__ import annotations

import re

from .base import BaseAgent, fmt_num

SYSTEM = ("Tu es l'agent Writing. Rédige en français, de façon factuelle, en citant les sources [S#] fournies. "
          "N'invente aucun chiffre ni aucune source.")


class WritingAgent(BaseAgent):
    code = "A4"

    def run(self, ctx) -> dict:
        p = ctx.task.payload
        if p.get("sections"):
            return self._sectioned(ctx)
        dossiers, analyses = ctx.inputs("research_dossier"), ctx.inputs("analysis")
        d_art, _ = dossiers[0] if dossiers else (None, "")
        a_art, _ = analyses[0] if analyses else (None, "")
        dmeta = d_art.metadata_ if d_art else {}
        ameta = a_art.metadata_ if a_art else {}
        sources, findings = dmeta.get("sources", []), dmeta.get("findings", {})
        version = ctx.task.rework_count + 1
        outputs = []
        if "report" in p.get("deliverables", ["report"]):
            lines = [f"# {ctx.mission.title}", "", f"*Rapport rédigé par A4 Writing — version {version}*", "",
                     "## Résumé", ""]
            lines += [f"- {f}" for f in ameta.get("findings", [])] or ["- Aucun constat chiffré disponible."]
            lines += ["", "## Contexte et objectif", "", ctx.mission.brief, "", "## Constats de la recherche", ""]
            for q, hits in findings.items():
                lines += [f"### {q}", ""]
                lines += [f"- {h['excerpt']} [{h['source']}]" for h in hits[:4]] or ["- Pas d'élément probant."]
                lines.append("")
            if ameta.get("metrics"):
                lines += ["## Analyse chiffrée", "", "| Série | Moyenne | Min | Max | Évolution % |", "|---|---|---|---|---|"]
                for name, m in ameta["metrics"].items():
                    lines.append(f"| {name} | {fmt_num(m['mean'])} | {fmt_num(m['min'])} | {fmt_num(m['max'])} | "
                                 f"{fmt_num(m['change_pct'])} |")
                lines.append("")
            if ctx.generative and (findings or ameta):
                prose = ctx.llm(SYSTEM, f"Brief : {ctx.mission.brief}\nConstats : {ameta.get('findings')}\n"
                                        f"Extraits : {findings}").text
                lines += ["## Développement", "", prose, ""]
            lines += ["## Recommandations", ""]
            recos = []
            for name, m in (ameta.get("metrics") or {}).items():
                if m.get("slope") is not None and m["slope"] < 0:
                    recos.append(f"Analyser les causes de la baisse de « {name} » et fixer un plan de correction.")
                elif m.get("slope") is not None and m["slope"] > 0:
                    recos.append(f"Consolider les leviers de la hausse de « {name} ».")
            recos.append("Vérifier les constats auprès des sources primaires avant toute décision engageante.")
            lines += [f"- {r}" for r in recos] + [""]
            for extra in p.get("required_sections", []):
                if f"## {extra}" not in "\n".join(lines):
                    lines += [f"## {extra}", "", "Voir les constats et recommandations ci-dessus.", ""]
            lines += ["## Limites et incertitudes", "",
                      f"- Niveau de confiance de l'analyse : {ameta.get('confidence', 'n/d')}."]
            lines += [f"- {n}" for n in dmeta.get("notes", [])]
            lines += ["", "## Sources", ""]
            lines += [f"- [{s['id']}] {s['title']}" + (f" — {s['url']}" if s.get("url") else "") for s in sources] \
                or ["- Aucune source externe."]
            if p.get("feedback"):
                lines += ["", "## Corrections apportées", ""] + [f"- Pris en compte : {f}" for f in p["feedback"]]
            art = ctx.write_artifact("document", "rapport", "\n".join(lines) + "\n",
                                     metadata={"based_on": [str(x.id) for x in (d_art, a_art) if x],
                                               "sources": sources, "metrics": ameta.get("metrics", {})})
            outputs.append(str(art.id))
        if "email" in p.get("deliverables", []):
            email = p.get("email") or {}
            subject = email.get("subject") or f"Synthèse : {ctx.mission.title}"
            body = ["Bonjour,", "", f"Voici la synthèse de la mission « {ctx.mission.title} » :", ""]
            body += [f"- {f}" for f in ameta.get("findings", [])[:5]] or ["- (pas de constat chiffré)"]
            body += ["", "Le rapport complet est disponible sur demande.", "", "Cordialement"]
            art = ctx.write_artifact("email_draft", "brouillon-email", "\n".join(body) + "\n", mime_type="text/plain",
                                     metadata={"to": email.get("to", ""), "subject": subject})
            outputs.append(str(art.id))
        return {"summary": f"{len(outputs)} document(s) rédigé(s) (version {version})", "output_artifacts": outputs,
                "confidence": ameta.get("confidence", "medium")}

    # ------------------------------------------------------------ section-driven documents (plan v2)
    def _sectioned(self, ctx) -> dict:
        p, m = ctx.task.payload, ctx.mission
        dossiers = ctx.inputs("research_dossier")
        dmeta = dossiers[0][0].metadata_ if dossiers else {}
        analyses = [a.metadata_ for a, _ in ctx.inputs("analysis")]
        by_focus = {a.get("focus", "synthesis"): a for a in analyses}
        evaluation = by_focus.get("evaluation", {})
        design = {a.name: a.metadata_ for a, _ in ctx.inputs("document")}.get("conception", {})
        packages = ctx.inputs("implementation_package")
        impl = packages[0][0].metadata_ if packages else {}
        sources = dmeta.get("sources", [])
        refs = [x for x in sources if x.get("kind") == "scholarly"]
        version = ctx.task.rework_count + 1
        doc_name = p.get("doc_name", "rapport")
        data = {"p": p, "m": m, "dmeta": dmeta, "analyses": analyses, "by_focus": by_focus, "evaluation": evaluation,
                "design": design, "impl": impl, "sources": sources, "refs": refs}
        lines = [f"# {m.title}", "", f"*{'Mémoire' if doc_name == 'memoire' else 'Document'} « {doc_name} » rédigé par "
                 f"A4 Writing — version {version}*", ""]
        rendered = {}
        for sec in p["sections"]:
            body = getattr(self, f"_s_{sec['source']}", self._s_missing)(data)
            rendered[sec["title"]] = "\n".join(body)
            lines += [f"## {sec['title']}", "", *body, ""]
        if ctx.generative and (sources or analyses):
            prose = ctx.llm(SYSTEM, f"Brief : {m.brief}\nSections : {list(rendered)}\nExtraits : {dmeta.get('findings')}").text
            lines += ["## Développement rédigé (LLM, à vérifier)", "", prose, ""]
        if p.get("feedback"):
            lines += ["## Corrections apportées", ""] + [f"- Pris en compte : {f}" for f in p["feedback"]] + [""]
        has_data = bool(evaluation.get("has_data")) if evaluation else None
        art = ctx.write_artifact("document", doc_name, "\n".join(lines) + "\n",
                                 metadata={"sources": sources, "metrics": {}, "sections": rendered,
                                           "has_experimental_data": has_data,
                                           "based_on": [str(a.id) for a, _ in dossiers]})
        outputs = [str(art.id)]
        if "email" in p.get("deliverables", []):
            email = p.get("email") or {}
            body = ["Bonjour,", "", f"Voici la synthèse de la mission « {m.title} » :", ""]
            body += [f"- {f}" for a in analyses for f in a.get("findings", [])][:5] or ["- (pas de constat)"]
            body += ["", "Le document complet est disponible sur demande.", "", "Cordialement"]
            e = ctx.write_artifact("email_draft", "brouillon-email", "\n".join(body) + "\n", mime_type="text/plain",
                                   metadata={"to": email.get("to", ""), "subject": email.get("subject") or f"Synthèse : {m.title}"})
            outputs.append(str(e.id))
        return {"summary": f"Document « {doc_name} » : {len(p['sections'])} sections, {len(sources)} source(s) "
                           f"(version {version})", "output_artifacts": outputs, "confidence": "medium"}

    @staticmethod
    def _s_missing(d):
        return ["Section sans contenu automatique : non documentée à ce stade."]

    @staticmethod
    def _s_summary(d):
        out = [f"Ce document porte sur : {d['m'].title}.", ""]
        out += [f"- {f}" for a in d["analyses"] for f in a.get("findings", [])]
        out.append(f"- Base documentaire : {len(d['sources'])} source(s), dont {len(d['refs'])} publication(s) "
                   "scientifique(s) identifiée(s) par DOI.")
        if d["impl"]:
            out.append(f"- Implémentation : {len(d['impl'].get('requirements', []))} exigence(s) structurée(s).")
        return out

    @staticmethod
    def _s_context(d):
        return [d["m"].brief.strip()]

    @staticmethod
    def _s_problem(d):
        brief = d["m"].brief
        key = [x.strip() for x in re.split(r"\n\s*\n", brief) if re.search(r"probl[ée]matique|objectif", x, re.I)]
        out = key[:3] or [brief.strip().split("\n")[0]]
        qs = d["dmeta"].get("questions") or d["p"].get("questions") or []
        if qs:
            out += ["", "Questions de recherche :"] + [f"- {q}" for q in qs]
        return out

    @staticmethod
    def _s_needs(d):
        out = []
        for q, hits in d["dmeta"].get("findings", {}).items():
            if re.search(r"besoin|attente|adoption|contexte|condition|march", q, re.I):
                out += [f"**{q}**", ""] + ([f"- {h['excerpt']} [{h['source']}]" for h in hits[:4]]
                                           or ["- Aucun élément probant dans les sources collectées."]) + [""]
        return out or ["Aucune question de la mission ne porte sur les besoins : étude à mener (entretiens, questionnaire)."]

    @staticmethod
    def _s_literature(d):
        out = []
        for q, hits in d["dmeta"].get("findings", {}).items():
            out += [f"### {q}", ""]
            out += [f"- {h['excerpt']} [{h['source']}]" for h in hits[:6]] or ["- Aucun élément probant trouvé."]
            out.append("")
        return out or ["Aucune source n'a été collectée."]

    @staticmethod
    def _s_sota_analysis(d):
        a = d["by_focus"].get("state_of_the_art", {})
        if not a:
            return ["Analyse de l'état de l'art non disponible."]
        refs = {r["id"]: r for r in d["refs"]}
        out = [f"- Répartition par année : " + ", ".join(f"{y} : {n}" for y, n in a.get("publications_by_year", {}).items())]
        out += ["- Principales revues / conférences : " + "; ".join(f"{v} ({n})" for v, n in a.get("top_venues", []))]
        out += ["", "Travaux les plus cités :"]
        out += [f"- {refs[i]['title']} [{i}] — {refs[i].get('cited_by', 0)} citation(s)" for i in a.get("most_cited", [])
                if i in refs]
        gaps = a.get("gaps", [])
        out += ["", "Lacunes identifiées :"] + ([f"- Peu ou pas d'éléments pour : {g}" for g in gaps]
                                                 or ["- Chaque question dispose d'au moins un élément dans les sources."])
        return out

    @staticmethod
    def _s_requirements(d):
        from .execution import extract_requirements
        reqs = d["impl"].get("requirements") or extract_requirements(d["m"].brief, d["p"].get("requirements") or [])
        if not reqs:
            return ["Aucune exigence explicite dans le brief : à définir avec le propriétaire."]
        return ["| ID | Exigence | Critère d'acceptation |", "|---|---|---|"] + \
            [f"| {r['id']} | {r['text']} | {r['acceptance']} |" for r in reqs]

    @staticmethod
    def _s_methodology(d):
        plan = d["m"].spec.get("_plan", {})
        out = ["Démarche suivie (plan de mission approuvé) :", ""]
        out += [f"{i}. {st['title']} ({st['agent']}) — {st.get('objective', '')}" for i, st in enumerate(plan.get("steps", []), 1)]
        dm = d["dmeta"]
        queries = sorted({r.get("query") for r in d["refs"] if r.get("query")})
        out += ["", f"Recherche documentaire : {len(d['sources']) - len(d['refs'])} source(s) web/documents et "
                    f"{len(d['refs'])} publication(s) via Crossref."]
        if queries:
            out.append("Requêtes bibliographiques : " + "; ".join(f"« {q} »" for q in queries[:10]) + ".")
        out.append("Critères d'inclusion : publications avec DOI et résumé ; contenu externe analysé contre "
                   "l'injection ; aucune référence générée.")
        if d["sources"]:
            out.append("Sources mobilisées : " + ", ".join(f"[{x['id']}]" for x in d["sources"][:8]) + ".")
        if d["design"].get("sections", {}).get("Méthodologie") and d["p"].get("doc_name") != "conception":
            out += ["", "Méthodologie définie lors de la conception :", "", d["design"]["sections"]["Méthodologie"]]
        out += [f"- Limite : {n}" for n in dm.get("notes", [])[:5]]
        return out

    @staticmethod
    def _s_architecture(d):
        from .execution import TECH
        stack = d["impl"].get("stack") or sorted({x.group(0) for x in TECH.finditer(d["m"].brief)}, key=str.lower)
        out = ["Proposition d'architecture (à valider par le propriétaire) :", "",
               "1. Acquisition des données (capteurs, caméra, saisie ou import).",
               "2. Traitement et analyse (algorithmes, modèles, calculs d'indicateurs).",
               "3. Stockage et traçabilité des mesures et résultats.",
               "4. Restitution (interface, tableaux de bord, rapports).", "",
               "Technologies citées dans la mission : " + (", ".join(stack) or "aucune précisée") + "."]
        if d["design"].get("sections", {}).get("Architecture technique") and d["p"].get("doc_name") != "conception":
            out += ["", d["design"]["sections"]["Architecture technique"]]
        return out

    @staticmethod
    def _s_test_protocol(d):
        from .execution import extract_requirements
        reqs = extract_requirements(d["m"].brief, d["p"].get("requirements") or [])
        out = ["| Exigence | Test | Indicateur mesuré |", "|---|---|---|"]
        out += [f"| {r['id']} | Vérifier : {r['text'][:90]} | taux de réussite, erreur vs méthode de référence |"
                for r in reqs] or ["| — | à définir | — |"]
        out += ["", "Règle : seuls des résultats mesurés sur des données réelles sont rapportés ; aucune donnée simulée "
                    "n'est présentée comme résultat."]
        return out

    @staticmethod
    def _s_success_criteria(d):
        plan = d["m"].spec.get("_plan", {})
        v = next((st for st in plan.get("steps", []) if st["agent"] == "A5"), {})
        crit = {k: x for k, x in v.get("payload", {}).get("criteria", {}).items() if k != "sections_by_document"}
        return [f"- {k} : {x}" for k, x in crit.items()] + ["- Chaque exigence satisfait son critère d'acceptation."]

    @staticmethod
    def _s_implementation(d):
        impl = d["impl"]
        if not impl:
            return ["Phase d'implémentation non exécutée."]
        t = impl.get("tests_run", {})
        out = [f"Exigences traitées : {len(impl.get('requirements', []))}. Pile technique : "
               f"{', '.join(impl.get('stack', [])) or 'non précisée'}."]
        out.append(f"Code exécuté en bac à sable : {t.get('passed', 0)}/{t.get('total', 0)} test(s) réussi(s)."
                   if t.get("executed") else "Aucun code de prototype n'a été fourni ni exécuté à ce stade.")
        return out

    @staticmethod
    def _s_tests(d):
        ev = d["evaluation"]
        out = [f"- {f}" for f in ev.get("findings", [])] or ["- Évaluation non réalisée."]
        return out + ["", "Le protocole de tests détaillé figure dans le document de conception."]

    @staticmethod
    def _s_results(d):
        ev = d["evaluation"]
        if not ev or not ev.get("has_data"):
            return ["Aucune donnée expérimentale n'a été fournie : aucun résultat expérimental n'est rapporté dans ce "
                    "document. Les résultats devront être obtenus en appliquant le protocole de tests à des mesures réelles."]
        out = []
        for name, mt in (ev.get("metrics") or {}).items():
            out.append(f"- {name} : moyenne {fmt_num(mt['mean'])}, min {fmt_num(mt['min'])}, max {fmt_num(mt['max'])} "
                       f"(n = {mt['n']}).")
        t = ev.get("tests_run") or {}
        if t.get("executed"):
            out.append(f"- Tests du prototype : {t['passed']}/{t['total']} réussis.")
        return out

    @staticmethod
    def _s_limits(d):
        out = [f"- {n}" for n in d["dmeta"].get("notes", [])]
        sota = d["by_focus"].get("state_of_the_art", {})
        out += [f"- Question peu documentée : {g}" for g in sota.get("gaps", [])]
        if not d["evaluation"].get("has_data"):
            out.append("- Pas de validation expérimentale à ce stade.")
        out.append("- Les extraits proviennent des résumés des publications : la lecture intégrale reste nécessaire.")
        return out

    @staticmethod
    def _s_conclusion(d):
        qs = d["dmeta"].get("findings", {})
        covered = sum(1 for h in qs.values() if h)
        return [f"{covered} question(s) de recherche sur {len(qs)} disposent d'éléments sourcés, appuyés sur "
                f"{len(d['refs'])} publication(s) scientifique(s).",
                "Prochaines étapes : développer et tester le prototype selon le protocole, puis intégrer les "
                "résultats mesurés au mémoire."]

    @staticmethod
    def _s_references(d):
        return [f"- [{x['id']}] {x['title']}" + (f" — {x['url']}" if x.get("url") else " — document fourni")
                for x in d["sources"]] or ["- Aucune source externe."]
