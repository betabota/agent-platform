from __future__ import annotations

import html
import re
from html.parser import HTMLParser
from typing import Any

STOPWORDS = set("""
les des une un le la de du et en au aux pour par sur dans avec sans est sont été être pas plus moins que qui quoi
dont ou où ce cet cette ces son sa ses leur leurs nous vous ils elles il elle on se ne ni mais donc car comme
the and for with from that this these those are was were been have has had not but you your their they them
what which when where who how why about into over under than then also such can will would could should
quel quelle quels quelles comment pourquoi quand faire fait font peut peuvent tout tous toute toutes entre
consulté consulte lire ligne isbn wikipédia wikipedia article articles portail
""".split())
_BOILERPLATE = re.compile(r"^\s*[↑^\[]|consulté le|\(consulté|portail\s*:|wikimedia commons|isbn|lire en ligne|"
                          r"aller au contenu|menu principal|modifier le code", re.I)


class _Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts: list[str] = []
        self.title = ""
        self._skip = 0
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript", "svg"):
            self._skip += 1
        if tag == "title":
            self._in_title = True
        if tag in ("p", "br", "div", "li", "h1", "h2", "h3", "h4", "tr", "section", "article"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript", "svg") and self._skip:
            self._skip -= 1
        if tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif not self._skip:
            self.parts.append(data)


def html_to_text(raw: str) -> tuple[str, str]:
    if "<" not in raw[:2000]:
        return "", raw
    p = _Text()
    p.feed(raw)
    text = html.unescape("".join(p.parts))
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text).strip()
    return p.title.strip(), text


def sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+|\n+", text)
    return [p.strip() for p in parts
            if 40 <= len(p.strip()) <= 600 and len(p.split()) >= 6 and not _BOILERPLATE.search(p)]


def keywords(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-zàâçéèêëîïôûùüÿœ0-9]{3,}", text.lower()) if w not in STOPWORDS}


def relevant(text: str, question: str, k: int = 3) -> list[str]:
    q = keywords(question)
    if not q:
        return []
    scored = []
    for sent in sentences(text):
        score = len(q & keywords(sent))
        if score >= (2 if len(q) >= 4 else 1):
            score += sent.rstrip().endswith((".", "!", "?"))
            scored.append((score, -len(sent), sent))
    scored.sort(reverse=True)
    return [s for _, _, s in scored[:k]]


def fmt_num(x: Any) -> str:
    if x is None:
        return "n/d"
    if isinstance(x, float) and x.is_integer():
        x = int(x)
    return f"{x}"


class BaseAgent:
    code = ""

    def run(self, ctx) -> dict:  # pragma: no cover - interface
        raise NotImplementedError
