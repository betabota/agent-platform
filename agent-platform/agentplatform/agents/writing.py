"""A4 — Writing: report and e-mail drafts. Never sends anything."""
from __future__ import annotations

from .base import BaseAgent, fmt_num

SYSTEM = ("Tu es l'agent Writing. Rédige en français, de façon factuelle, en citant les sources [S#] fournies. "
          "N'invente aucun chiffre ni aucune source.")


class WritingAgent(BaseAgent):
    code = "A4"

    def run(self, ctx) -> dict:
        p = ctx.task.payload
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
