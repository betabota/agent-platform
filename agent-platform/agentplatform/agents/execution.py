"""A7 — Execution: the only agent that acts externally, with a single-use token bound to the approved hash."""
from __future__ import annotations

import json
import re

from sqlalchemy import select

from .. import approvals, audit
from ..errors import AgentError, PolicyViolation
from ..models import ExternalAction, Integration
from ..orchestrator import external_subject
from ..tools.connectors import get_connector
from ..util import utcnow
from .base import BaseAgent


HARNESS = r'''
import json, sys, traceback, io, contextlib
d = json.load(sys.stdin)
ns = {"__name__": "prototype"}
out = {"loaded": False, "tests": []}
try:
    exec(compile(d.get("code", ""), "prototype.py", "exec"), ns)
    exec(compile(d.get("tests", ""), "tests.py", "exec"), ns)
    out["loaded"] = True
except Exception:
    out["load_error"] = traceback.format_exc()[-1500:]
if out["loaded"]:
    for name in sorted(k for k in ns if k.startswith("test_") and callable(ns[k])):
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                ns[name]()
            out["tests"].append({"name": name, "ok": True, "output": buf.getvalue()[-500:]})
        except Exception as e:
            out["tests"].append({"name": name, "ok": False, "error": f"{type(e).__name__}: {e}"[:500]})
print(json.dumps(out))
'''
BULLET = re.compile(r"^\s*(?:[-•*]|\d+[.)])\s+(.{8,300})$")
TECH = re.compile(r"\b(Python|MediaPipe|OpenCV|TensorFlow|PyTorch|Keras|scikit-learn|Streamlit|Flask|FastAPI|Django|"
                  r"React|Flutter|Kotlin|Android|iOS|Swift|Java|JavaScript|TypeScript|Node\.?js|PostgreSQL|MySQL|"
                  r"SQLite|MongoDB|Docker|Pandas|NumPy|Matplotlib|Plotly|YOLO|OpenPose|Unity|Arduino|"
                  r"Raspberry Pi|AWS|Azure|GCP|Firebase)\b", re.I)


TRIGGER = re.compile(r"permettre|fonctionnalit|exigences? fonctionnel|(syst[èe]me|prototype|application|plateforme|"
                     r"outil|logiciel) (devra|doit|permet)", re.I)


def extract_requirements(brief: str, explicit: list) -> list[dict]:
    """Functional requirements = bullet lists introduced by a requirement sentence (fallback: every bullet)."""
    items, collecting = [str(x) for x in explicit], False
    if not items:
        for line in brief.splitlines():
            m = BULLET.match(line)
            if m and collecting:
                items.append(m.group(1).strip().rstrip(".;"))
            elif line.strip():
                collecting = bool(TRIGGER.search(line) and line.rstrip().endswith(":"))
        if not items:
            items = [m.group(1).strip().rstrip(".;") for line in brief.splitlines() if (m := BULLET.match(line))]
    return [{"id": f"EX{i:02d}", "text": txt,
             "acceptance": f"« {txt[:80]} » démontré par un test automatisé ou une mesure sur données réelles, "
                           "résultat enregistré dans le dossier de tests."} for i, txt in enumerate(items[:40], 1)]


def tech_stack(text: str) -> list[str]:
    found: dict[str, str] = {}
    for x in TECH.finditer(text):
        name = x.group(0)
        if name.lower() not in found or (found[name.lower()].islower() and not name.islower()):
            found[name.lower()] = name
    return sorted(found.values(), key=str.lower)


class ExecutionAgent(BaseAgent):
    code = "A7"

    def run(self, ctx) -> dict:
        if ctx.task.kind == "implement":
            return self._implement(ctx)
        t, s = ctx.task, ctx.s
        ea = s.get(ExternalAction, t.external_action_id)
        ctx.policy.check("A7", "external.execute", mission=ctx.mission, task_id=t.id)
        if ctx.mission.external_frozen or ea.status == "frozen":
            raise PolicyViolation("actions externes gelées sur cette mission", code="frozen")
        approvals.consume_token(s, approval_id=t.approval_id, token=ctx.token or "", subject=external_subject(ea),
                                agent="A7", task_id=t.id)
        integ = s.execute(select(Integration).where(Integration.code == ea.integration)).scalar_one()
        connector = get_connector(integ)
        ea.status = "executing"
        ex = ctx._exec("external", f"{ea.integration}.{ea.action}", ea.risk, ea.request, external_action_id=ea.id)
        # Token consumption and the "executing" state are committed BEFORE the side effect: a later rollback can
        # never make an approval reusable, and an action is never retried automatically.
        s.commit()
        try:
            receipt = connector.execute(ea.action, ea.request["params"])
        except Exception as e:
            s.rollback()
            ea, ex = s.get(ExternalAction, ea.id), s.merge(ex)
            ea.status, ea.error = "failed", {"message": str(e)[:1000]}
            ctx._finish(ex, "failed", str(e))
            audit.append(s, actor_id="A7", action="external_action.failed", entity_type="external_action",
                         entity_id=ea.id, mission_id=ea.mission_id, after={"error": str(e)[:500]})
            s.commit()
            raise AgentError("permanent", "external_action_failed",
                             f"échec de {ea.integration}.{ea.action} : {e} — nouvelle approbation requise",
                             retryable=False) from e
        ea.status, ea.receipt, ea.executed_at = "succeeded", receipt, utcnow()
        ctx._finish(ex, "succeeded", json.dumps(receipt, ensure_ascii=False)[:2000], 0)
        audit.append(s, actor_id="A7", action="external_action.executed", entity_type="external_action",
                     entity_id=ea.id, mission_id=ea.mission_id, after={"receipt": receipt, "at": utcnow().isoformat()})
        s.commit()
        art = ctx.write_artifact("execution_receipt", f"recu-{ea.integration}-{ea.action}",
                                 json.dumps({"external_action_id": str(ea.id), "receipt": receipt}, ensure_ascii=False,
                                            indent=2), mime_type="application/json")
        return {"summary": f"{ea.integration}.{ea.action} exécutée", "receipt": receipt,
                "output_artifacts": [str(art.id)], "confidence": "high"}

    def _implement(self, ctx) -> dict:
        """Internal technical work: no external effect, code only runs in the network-less sandbox."""
        p, m = ctx.task.payload, ctx.mission
        reqs = extract_requirements(m.brief, p.get("requirements") or [])
        design = [(a, txt) for a, txt in ctx.inputs("document")]
        corpus = m.brief + "\n" + "\n".join(txt for _, txt in design) + "\n" + json.dumps(m.spec.get("sources", {}))
        stack = tech_stack(corpus)
        impl = p.get("implementation") or {}
        tests_run: dict = {"executed": False, "total": 0, "passed": 0, "failed": 0}
        if impl.get("code") and impl.get("tests"):
            res = ctx.sandbox(HARNESS, {"code": impl["code"], "tests": impl["tests"]})
            passed = sum(t["ok"] for t in res["tests"])
            tests_run = {"executed": res["loaded"], "total": len(res["tests"]), "passed": passed,
                         "failed": len(res["tests"]) - passed, "details": res["tests"],
                         "load_error": res.get("load_error")}
        lines = [f"# Dossier d'implémentation — {m.title}", "", "*Produit par A7 Execution (travail interne, aucun effet "
                 "externe).*", "", "## Périmètre fonctionnel", "", "| ID | Exigence | Critère d'acceptation | Statut |",
                 "|---|---|---|---|"]
        status = "testé" if tests_run["executed"] else "à implémenter"
        lines += [f"| {r['id']} | {r['text']} | {r['acceptance']} | {status} |" for r in reqs] or \
            ["| — | Aucune exigence explicite dans le brief | Préciser spec.requirements | — |"]
        lines += ["", "## Pile technique identifiée", ""]
        lines += [f"- {t}" for t in stack] or ["- Aucune technologie nommée dans le brief ou la conception."]
        lines += ["", "## Plan de développement", "", "1. Mise en place de l'environnement et du dépôt de code.",
                  *[f"{i}. Implémenter {r['id']} — {r['text']}" for i, r in enumerate(reqs, 2)],
                  f"{len(reqs) + 2}. Intégration, tests automatisés et mesure des critères d'acceptation.", "",
                  "## Plan de tests", "", "| Exigence | Test | Données nécessaires |", "|---|---|---|"]
        lines += [f"| {r['id']} | Vérifier : {r['text'][:90]} | mesures réelles ou jeu de test annoté |" for r in reqs]
        lines += ["", "## Exécution du code", ""]
        if tests_run["executed"]:
            lines.append(f"Code fourni exécuté en bac à sable sans réseau : {tests_run['passed']}/{tests_run['total']} "
                         "test(s) réussi(s).")
            lines += [f"- {t['name']} : {'OK' if t['ok'] else 'ÉCHEC — ' + t.get('error', '')}" for t in tests_run["details"]]
        elif tests_run.get("load_error"):
            lines.append(f"Le code fourni n'a pas pu être chargé : {tests_run['load_error'][-300:]}")
        else:
            lines.append("Aucun code fourni (spec.implementation.code / tests) : aucun test exécuté, aucun résultat revendiqué.")
        lines += ["", "## Limites", "", "- Sans fournisseur LLM configuré, A7 n'écrit pas le code du prototype ; il "
                  "structure l'implémentation et exécute le code fourni.", "- Le bac à sable n'a ni réseau ni accès "
                  "caméra : les tests portant sur la capture vidéo doivent être menés sur l'appareil cible."]
        art = ctx.write_artifact("implementation_package", "dossier-implementation", "\n".join(lines) + "\n",
                                 metadata={"requirements": reqs, "stack": stack, "tests_run": tests_run})
        return {"summary": f"{len(reqs)} exigence(s), pile : {', '.join(stack) or 'non précisée'}, "
                           f"tests exécutés : {tests_run['passed']}/{tests_run['total']}",
                "output_artifacts": [str(art.id)], "confidence": "high" if tests_run["executed"] else "medium"}
