"""A3 — Analysis: computations in the network-less sandbox + synthesis with confidence."""
from __future__ import annotations

from collections import Counter

from ..errors import AgentError
from .base import STOPWORDS, BaseAgent, fmt_num

CODE = r'''
import json, sys, statistics, re, collections
d = json.load(sys.stdin)
out = {"series": {}}
for name, vals in d.get("data", {}).items():
    v = [float(x) for x in vals]
    if not v:
        continue
    n = len(v); mean = sum(v) / n; slope = None
    if n > 1:
        mx = (n - 1) / 2
        den = sum((x - mx) ** 2 for x in range(n))
        slope = sum((x - mx) * (y - mean) for x, y in zip(range(n), v)) / den
    out["series"][name] = {"n": n, "mean": round(mean, 2), "median": round(statistics.median(v), 2),
        "min": min(v), "max": max(v), "stdev": round(statistics.pstdev(v), 2),
        "slope": None if slope is None else round(slope, 2),
        "change_pct": None if v[0] == 0 else round((v[-1] - v[0]) / abs(v[0]) * 100, 2)}
stop = set(d.get("stop", []))
words = re.findall(r"[a-zàâçéèêëîïôûùüÿœ]{4,}", d.get("text", "").lower())
out["top_terms"] = collections.Counter(w for w in words if w not in stop).most_common(10)
print(json.dumps(out))
'''


class AnalysisAgent(BaseAgent):
    code = "A3"

    def run(self, ctx) -> dict:
        p = ctx.task.payload
        data = p.get("data") or {}
        for name, vals in data.items():
            if not isinstance(vals, list) or not all(isinstance(x, (int, float)) for x in vals):
                raise AgentError("permanent", "invalid_data", f"série « {name} » : valeurs numériques attendues")
        dossiers = ctx.inputs("research_dossier")
        dossier_meta = dossiers[0][0].metadata_ if dossiers else {}
        text = "\n".join(h["excerpt"] for hits in dossier_meta.get("findings", {}).values() for h in hits)
        res = ctx.sandbox(CODE, {"data": data, "text": text, "stop": sorted(STOPWORDS)})
        n_sources = len(dossier_meta.get("sources", []))
        lines = ["# Analyse", "", f"Mission : {ctx.mission.title}", ""]
        if res["series"]:
            lines += ["## Indicateurs (calculés en bac à sable)", "",
                      "| Série | n | Moyenne | Médiane | Min | Max | Écart-type | Pente | Évolution % |",
                      "|---|---|---|---|---|---|---|---|---|"]
            for name, m in res["series"].items():
                lines.append(f"| {name} | {m['n']} | {fmt_num(m['mean'])} | {fmt_num(m['median'])} | {fmt_num(m['min'])} | "
                             f"{fmt_num(m['max'])} | {fmt_num(m['stdev'])} | {fmt_num(m['slope'])} | {fmt_num(m['change_pct'])} |")
            lines.append("")
        findings = []
        for name, m in res["series"].items():
            if m["slope"] is not None:
                trend = "hausse" if m["slope"] > 0 else "baisse" if m["slope"] < 0 else "stabilité"
                findings.append(f"« {name} » : tendance à la {trend} (pente {fmt_num(m['slope'])}, "
                                f"évolution {fmt_num(m['change_pct'])} %), moyenne {fmt_num(m['mean'])}.")
        if res["top_terms"]:
            findings.append("Thèmes dominants des sources : " + ", ".join(t for t, _ in res["top_terms"][:6]) + ".")
        findings.append(f"Base documentaire : {n_sources} source(s) exploitée(s).")
        focus = p.get("focus", "synthesis")
        extra_meta: dict = {"focus": focus}
        if focus == "state_of_the_art":
            sota_lines, sota = self._state_of_the_art(dossier_meta)
            lines += sota_lines
            findings += sota["findings"]
            extra_meta |= sota
        elif focus == "evaluation":
            ev_lines, ev = self._evaluation(ctx, res["series"])
            lines += ev_lines
            findings += ev["findings"]
            extra_meta |= ev
        lines += ["## Constats", ""] + [f"- {f}" for f in findings]
        confidence = "high" if n_sources >= 3 and res["series"] else "medium" if n_sources or res["series"] else "low"
        lines += ["", "## Niveau de confiance", "", f"**{confidence}** — fondé sur {n_sources} source(s) et "
                  f"{len(res['series'])} série(s) de données."]
        art = ctx.write_artifact("analysis", "analyse", "\n".join(lines) + "\n",
                                 metadata={**extra_meta, "metrics": res["series"], "top_terms": res["top_terms"], "data": data,
                                           "findings": findings, "confidence": confidence,
                                           "dossier_id": str(dossiers[0][0].id) if dossiers else None})
        return {"summary": f"{len(res['series'])} série(s) analysée(s), confiance {confidence}"
                           + (f", focus {focus}" if focus != "synthesis" else ""),
                "output_artifacts": [str(art.id)], "confidence": confidence}

    @staticmethod
    def _state_of_the_art(meta: dict) -> tuple[list[str], dict]:
        refs = meta.get("references", [])
        by_year = Counter(r["year"] for r in refs if r.get("year"))
        venues = Counter(r["venue"] for r in refs if r.get("venue"))
        top = sorted(refs, key=lambda r: r.get("cited_by", 0), reverse=True)[:5]
        hits = meta.get("findings", {})
        coverage = {q: len([h for h in hits.get(q, [])]) for q in meta.get("questions", [])}
        gaps = [q for q, n in coverage.items() if n == 0]
        lines = ["", "## État de l'art (publications indexées par Crossref)", "",
                 f"- Publications retenues : {len(refs)} (toutes avec DOI)."]
        if by_year:
            lines += ["", "| Année | Publications |", "|---|---|"] + [f"| {y} | {n} |" for y, n in sorted(by_year.items())]
        if venues:
            lines += ["", "Principales revues / conférences : " + "; ".join(f"{v} ({n})" for v, n in venues.most_common(5))]
        if top:
            lines += ["", "Publications les plus citées :"] + [f"- [{r['id']}] {r['title']} — {r.get('cited_by', 0)} citation(s)"
                                                             for r in top]
        lines += ["", "## Couverture des questions et lacunes", "", "| Question | Éléments trouvés |", "|---|---|"]
        lines += [f"| {q} | {n} |" for q, n in coverage.items()]
        findings = []
        if refs:
            years = sorted(by_year)
            findings.append(f"{len(refs)} publication(s) scientifique(s) identifiée(s)"
                            + (f", de {years[0]} à {years[-1]}" if years else "") + ".")
        if gaps:
            findings.append(f"{len(gaps)} question(s) sans élément probant dans les sources : à approfondir.")
        return lines, {"findings": findings, "publications_by_year": dict(sorted(by_year.items())),
                       "top_venues": venues.most_common(5), "most_cited": [r["id"] for r in top],
                       "coverage": coverage, "gaps": gaps}

    @staticmethod
    def _evaluation(ctx, series: dict) -> tuple[list[str], dict]:
        packages = ctx.inputs("implementation_package")
        tests = packages[0][0].metadata_.get("tests_run") if packages else None
        has_data = bool(series) or bool(tests and tests.get("executed"))
        lines = ["", "## Évaluation expérimentale", ""]
        findings = []
        if tests and tests.get("executed"):
            lines.append(f"- Tests exécutés en bac à sable : {tests['passed']} réussi(s) / {tests['total']} "
                         f"({tests['failed']} échec(s)).")
            findings.append(f"Tests du prototype : {tests['passed']}/{tests['total']} réussis (exécution réelle).")
        if series:
            lines.append(f"- {len(series)} série(s) de mesures fournies analysées (voir indicateurs).")
        if not has_data:
            lines.append("- Aucune donnée expérimentale ni code exécutable fourni : aucun résultat n'est rapporté.")
            findings.append("Aucune donnée expérimentale disponible : les résultats restent à mesurer.")
        return lines, {"findings": findings, "has_data": has_data, "tests_run": tests or {}}
