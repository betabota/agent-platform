"""Web search for A2. Every request goes through the policy-checked egress (ctx.web_fetch).

wikipedia: free, no key (encyclopedic sources only). brave: whole web, needs AP_SEARCH_API_KEY."""
from __future__ import annotations

import html
import json
import re
from dataclasses import dataclass
from urllib.parse import quote, quote_plus

from ..config import get_settings
from ..errors import AgentError




@dataclass
class Hit:
    title: str
    url: str
    snippet: str


def _strip(s: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", s)).strip()


def parse_wikipedia(payload: str, lang: str) -> list[Hit]:
    data = json.loads(payload)
    return [Hit(r["title"], f"https://{lang}.wikipedia.org/wiki/{quote(r['title'].replace(' ', '_'))}",
                _strip(r.get("snippet", "")))
            for r in (data.get("query") or {}).get("search", [])]


def search(ctx, query: str, n: int = 5) -> list[Hit]:
    cfg = get_settings()
    backend = cfg.search_backend
    if backend == "brave":
        if not cfg.search_api_key:
            raise AgentError("permanent", "search_not_configured", "AP_SEARCH_API_KEY manquant pour Brave Search")
        res = ctx.web_fetch(f"https://api.search.brave.com/res/v1/web/search?q={quote_plus(query)}&count={n}",
                            headers={"Accept": "application/json", "X-Subscription-Token": cfg.search_api_key})
        data = json.loads(res.text)
        return [Hit(r.get("title", ""), r["url"], _strip(r.get("description", "")))
                for r in (data.get("web") or {}).get("results", [])][:n]
    if backend == "wikipedia":
        lang = cfg.search_lang
        res = ctx.web_fetch(f"https://{lang}.wikipedia.org/w/api.php?action=query&list=search&format=json"
                            f"&srlimit={n}&srsearch={quote_plus(query)}")
        return parse_wikipedia(res.text, lang)[:n]
    raise AgentError("permanent", "search_not_configured", f"moteur de recherche inconnu : {backend}")


# ------------------------------------------------------------------ scholarly (Crossref, free, no key)
# Small FR→EN glossary of common scientific vocabulary: most indexed literature is in English.
GLOSSARY = {
    "vision par ordinateur": "computer vision", "intelligence artificielle": "artificial intelligence",
    "apprentissage automatique": "machine learning", "apprentissage profond": "deep learning",
    "réseau de neurones": "neural network", "rééducation": "rehabilitation", "kinésithérapie": "physiotherapy",
    "estimation de pose": "pose estimation", "estimation de la pose": "pose estimation",
    "angles articulaires": "joint angles", "angle articulaire": "joint angle",
    "amplitude des mouvements": "range of motion", "amplitude de mouvement": "range of motion",
    "analyse du mouvement": "motion analysis", "mouvements": "movement", "mouvement": "movement",
    "fiabilité": "reliability", "validité": "validity", "précision": "accuracy", "symétrie": "symmetry",
    "sport": "sport", "sportive": "sports", "sportif": "sports", "santé": "health", "patients": "patients",
    "suivi": "monitoring", "évaluation": "assessment", "exercices": "exercises", "exercice": "exercise",
    "caméra": "camera", "smartphone": "smartphone", "plateforme": "platform", "application mobile": "mobile app",
    "capteurs": "sensors", "capteur": "sensor", "blessures": "injuries", "blessure": "injury",
    "récupération": "recovery", "performance": "performance", "éthique": "ethics", "adoption": "adoption",
    "télémédecine": "telemedicine", "télé-rééducation": "telerehabilitation", "données": "data",
    "commerce électronique": "e-commerce", "marché": "market", "entreprises": "companies",
    "transformation digitale": "digital transformation", "numérique": "digital",
}


@dataclass
class Reference:
    title: str
    authors: list[str]
    year: int | None
    venue: str
    doi: str
    url: str
    abstract: str
    cited_by: int
    kind: str

    def citation(self) -> str:
        auth = ", ".join(self.authors[:3]) + (" et al." if len(self.authors) > 3 else "")
        return f"{auth or 'Auteur non renseigné'} ({self.year or 's.d.'}). {self.title}. {self.venue or ''} DOI : {self.doi}"


def english_query(text: str) -> str:
    low = text.lower()
    found = []
    for fr in sorted(GLOSSARY, key=len, reverse=True):
        if fr in low:
            found.append(GLOSSARY[fr])
            low = low.replace(fr, " ")
    for w in re.findall(r"\b[A-Z][A-Za-z0-9]+(?:\s[A-Z][a-z0-9]+)?\b", text):
        if w.lower() not in {"quel", "quelle", "quels", "quelles", "comment", "dans", "les", "des"} and len(w) > 2:
            found.append(w)  # proper nouns / tools (MediaPipe, OpenCV…)
    return " ".join(dict.fromkeys(found))


def parse_crossref(payload: str) -> list[Reference]:
    items = json.loads(payload).get("message", {}).get("items", [])
    out = []
    for w in items:
        if not w.get("DOI") or not (w.get("title") or [""])[0]:
            continue
        year = ((w.get("issued") or {}).get("date-parts") or [[None]])[0][0]
        authors = [" ".join(x for x in (a.get("given"), a.get("family")) if x) for a in w.get("author") or []]
        out.append(Reference(title=_strip(w["title"][0]), authors=[a for a in authors if a], year=year,
                             venue=_strip((w.get("container-title") or [""])[0]), doi=w["DOI"],
                             url=f"https://doi.org/{w['DOI']}",
                             abstract=re.sub(r"^\s*abstract\s*", "", re.sub(r"\s+", " ", _strip(w.get("abstract") or "")),
                                             flags=re.I),
                             cited_by=int(w.get("is-referenced-by-count") or 0), kind=w.get("type", "")))
    return out


def scholarly_search(ctx, query: str, n: int = 5) -> list[Reference]:
    """Real, verifiable publications only (DOI from Crossref); nothing is generated."""
    url = ("https://api.crossref.org/works?rows=" + str(n) + "&query.bibliographic=" + quote_plus(query)
           + "&filter=type:journal-article,type:proceedings-article,type:book-chapter,has-abstract:true"
           + "&select=DOI,title,author,issued,container-title,abstract,is-referenced-by-count,type")
    res = ctx.web_fetch(url)
    return parse_crossref(res.text)
