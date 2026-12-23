"""A6 — Content Creator: posts, presentation outlines. Never publishes."""
from __future__ import annotations

from .base import BaseAgent


class ContentCreatorAgent(BaseAgent):
    code = "A6"

    def run(self, ctx) -> dict:
        p = ctx.task.payload
        analyses = ctx.inputs("analysis")
        ameta = analyses[0][0].metadata_ if analyses else {}
        findings = ameta.get("findings", [])
        terms = [t for t, _ in ameta.get("top_terms", [])[:5]]
        limit = int(p.get("max_post_chars", 1300))
        outputs = []
        for fmt in p.get("formats", ["linkedin_post"]):
            if fmt == "linkedin_post":
                parts = [f"{ctx.mission.title}", ""] + [f"• {f}" for f in findings[:3]]
                parts += ["", "Qu'en pensez-vous ?"]
                if terms:
                    parts += ["", " ".join("#" + t.replace(" ", "") for t in terms[:4])]
                text = "\n".join(parts)
                if len(text) > limit:
                    text = text[: limit - 1].rsplit(" ", 1)[0] + "…"
                art = ctx.write_artifact("content_asset", "post-linkedin", text, mime_type="text/plain",
                                         metadata={"format": fmt, "max_chars": limit})
            elif fmt == "presentation_outline":
                slides = [("Titre", ctx.mission.title), ("Contexte", ctx.mission.brief[:300])]
                slides += [(f"Constat {i}", f) for i, f in enumerate(findings[:3], 1)]
                slides.append(("Prochaines étapes", "Valider les constats et décider des actions."))
                md = "# Plan de présentation\n\n" + "\n".join(f"{i}. **{t}** — {c}" for i, (t, c) in enumerate(slides, 1))
                art = ctx.write_artifact("content_asset", "plan-presentation", md + "\n", metadata={"format": fmt})
            else:
                continue
            outputs.append(str(art.id))
        return {"summary": f"{len(outputs)} contenu(s) créé(s)", "output_artifacts": outputs,
                "confidence": ameta.get("confidence", "medium")}
