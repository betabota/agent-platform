"""A3 — Analysis: computations in the network-less sandbox + synthesis with confidence."""
from __future__ import annotations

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
        lines += ["## Constats", ""] + [f"- {f}" for f in findings]
        confidence = "high" if n_sources >= 3 and res["series"] else "medium" if n_sources or res["series"] else "low"
        lines += ["", "## Niveau de confiance", "", f"**{confidence}** — fondé sur {n_sources} source(s) et "
                  f"{len(res['series'])} série(s) de données."]
        art = ctx.write_artifact("analysis", "analyse", "\n".join(lines) + "\n",
                                 metadata={"metrics": res["series"], "top_terms": res["top_terms"], "data": data,
                                           "findings": findings, "confidence": confidence,
                                           "dossier_id": str(dossiers[0][0].id) if dossiers else None})
        return {"summary": f"{len(res['series'])} série(s) analysée(s), confiance {confidence}",
                "output_artifacts": [str(art.id)], "confidence": confidence}
