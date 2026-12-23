"""A5 — Validation: independent quality control, verdict approved / changes_requested / rejected."""
from __future__ import annotations

import re

from ..security import scan_injection, scan_secrets
from .analysis import CODE as RECOMPUTE
from .base import BaseAgent, fmt_num

PLACEHOLDER = re.compile(r"\bTODO\b|\bTBD\b|\[À COMPLÉTER\]|lorem ipsum", re.I)


class ValidationAgent(BaseAgent):
    code = "A5"

    def run(self, ctx) -> dict:
        crit = ctx.task.payload.get("criteria") or {}
        checks, blocking, security_fail = [], [], False

        def check(name: str, ok: bool, detail: str, *, block: bool = True):
            checks.append({"artifact": name, "ok": ok, "detail": detail})
            if not ok and block:
                blocking.append(f"{name} : {detail}")

        arts = ctx.inputs()
        if not arts:
            check("livrables", False, "aucun livrable à valider")
        for art, text in arts:
            label = f"{art.name} v{art.version}"
            if scan_secrets(text) or "[SECRET MASQUÉ]" in text:
                security_fail = True
                check(label, False, "secret détecté dans le livrable")
            check(label, not scan_injection(text), "aucune instruction suspecte")
            check(label, not PLACEHOLDER.search(text), "aucun texte provisoire (TODO, lorem ipsum…)")
            check(label, len(text.strip()) > 20, "contenu non vide")
            if art.kind == "document":
                for sec in ["Résumé", "Sources", *crit.get("required_sections", [])]:
                    check(label, f"## {sec}" in text, f"section « {sec} » présente")
                known = {s["id"] for s in art.metadata_.get("sources", [])}
                cited = set(re.findall(r"\[(S\d+)\]", text))
                check(label, cited <= known, f"citations valides ({sorted(cited - known) or 'toutes connues'})")
                if known:
                    check(label, bool(cited), "au moins une source citée")
                words = len(text.split())
                if crit.get("min_report_words"):
                    check(label, words >= int(crit["min_report_words"]), f"{words} mots (min. {crit['min_report_words']})")
                metrics = art.metadata_.get("metrics") or {}
                if metrics:
                    data = {}
                    for bid in art.metadata_.get("based_on", []):
                        b, _ = ctx.read_artifact(bid)
                        if b.kind == "analysis":
                            data = b.metadata_.get("data", {})
                    recomputed = ctx.sandbox(RECOMPUTE, {"data": data})["series"] if data else {}
                    for name, m in metrics.items():
                        r = recomputed.get(name)
                        same = r is not None and r["mean"] == m["mean"] and r["max"] == m["max"]
                        check(label, same, f"« {name} » : moyenne {fmt_num(m['mean'])} recalculée indépendamment")
                        check(label, fmt_num(m["mean"]) in text, f"« {name} » : valeur citée dans le texte")
            elif art.kind == "email_draft":
                check(label, bool(art.metadata_.get("subject")), "objet présent")
                check(label, len(text) <= 5000, "longueur ≤ 5000 caractères")
            elif art.kind == "content_asset" and art.metadata_.get("format") == "linkedin_post":
                limit = int(crit.get("max_post_chars", 1300))
                check(label, len(text) <= limit, f"{len(text)} caractères (max. {limit})")

        verdict = "rejected" if security_fail else "changes_requested" if blocking else "approved"
        lines = ["# Rapport de validation", "", f"**Verdict : {verdict}**", "", "| Livrable | Contrôle | Résultat |",
                 "|---|---|---|"]
        lines += [f"| {c['artifact']} | {c['detail']} | {'OK' if c['ok'] else 'ÉCHEC'} |" for c in checks]
        if blocking:
            lines += ["", "## Corrections demandées", ""] + [f"- {b}" for b in blocking]
        art = ctx.write_artifact("validation_report", "rapport-validation", "\n".join(lines) + "\n",
                                 metadata={"verdict": verdict, "checks": checks})
        return {"summary": f"Verdict {verdict} ({sum(c['ok'] for c in checks)}/{len(checks)} contrôles OK)",
                "verdict": verdict, "feedback": blocking, "output_artifacts": [str(art.id)],
                "confidence": "high"}
