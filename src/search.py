"""Small keyword ranking for the MCP servers: tokenise, light stemming, weighted fields, IDF. No dependencies."""
from __future__ import annotations

import math
import re
from typing import Callable, Iterable

STOP = set(
    "a an and are as at be by can do does for from get getting give how i in into is it its me my of on or our "
    "please some that the their them this to use using want what when where which who with you your data tool "
    "tools scrape scraper scrapers scraping extract extractor crawl crawler find finder agent agents actor actors "
    "list lists all any via".split()
)
# A few equivalences users type in place of the catalogue's words.
SYNONYMS = {
    "twitter": ["x"], "tweet": ["x", "post"], "tweets": ["x", "post"], "x": ["twitter"],
    "fb": ["facebook"], "ig": ["instagram"], "yt": ["youtube"], "gmaps": ["google", "map"],
    "company": ["business", "compani"], "companies": ["business", "compani"], "business": ["compani"],
    "lead": ["contact", "email"], "contact": ["email", "phone"],
    "price": ["pric"], "cost": ["price"], "cheap": ["price"],
    "job": ["hire", "hiring"], "hiring": ["job"], "career": ["job"],
    "review": ["rating"], "rating": ["review"], "house": ["property", "real", "estate"], "home": ["property"],
    "apartment": ["rent", "property"], "rental": ["rent", "property"], "realestate": ["real", "estate", "property"],
    "hotel": ["travel"], "flight": ["travel"], "video": ["youtube"], "spreadsheet": ["sheet"], "gsheet": ["sheet"],
    "crm": ["hubspot"], "chat": ["slack"], "vector": ["qdrant", "rag"], "rag": ["qdrant", "vector"],
    "seo": ["search", "keyword", "rank"], "serp": ["search", "google"], "transcript": ["subtitl", "caption"],
}


def stem(word: str) -> str:
    for suffix, keep in (("ies", "y"), ("sses", "ss"), ("ing", ""), ("es", ""), ("s", ""), ("ed", "")):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            return word[: -len(suffix)] + keep
    return word


def words(text: str) -> list[str]:
    text = re.sub(r"([a-z])([A-Z])", r"\1 \2", text or "")  # camelCase output fields -> words
    return [w for w in re.findall(r"[a-z0-9]+", text.lower()) if w]


def tokens(text: str) -> list[str]:
    return [stem(w) for w in words(text)]


def query_tokens(text: str) -> list[str]:
    out: list[str] = []
    for w in words(text):
        if w in STOP:
            continue
        out.append(stem(w))
    return list(dict.fromkeys(out))


def expansions(tok: str) -> list[str]:
    return [stem(s) for s in SYNONYMS.get(tok, [])]


def norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


class Index:
    """Weighted bag of words per document. fields(doc) -> [(text, weight)]."""

    def __init__(self, docs: list, fields: Callable[[object], Iterable[tuple[str, float]]]):
        self.docs = docs
        self.bags: list[dict[str, float]] = []
        df: dict[str, int] = {}
        for doc in docs:
            bag: dict[str, float] = {}
            for text, weight in fields(doc):
                for tok in set(tokens(text)):
                    if weight > bag.get(tok, 0.0):
                        bag[tok] = weight
            self.bags.append(bag)
            for tok in bag:
                df[tok] = df.get(tok, 0) + 1
        n = max(len(docs), 1)
        self.idf = {tok: math.log(1 + n / c) for tok, c in df.items()}

    def score(self, i: int, qtoks: list[str]) -> tuple[float, int]:
        bag = self.bags[i]
        total = 0.0
        hits = 0
        for tok in qtoks:
            best = bag.get(tok, 0.0) * self.idf.get(tok, 0.0)
            if best == 0.0 and len(tok) >= 5:
                # prefix match for longer words (e.g. "rental" vs "rent", "transcript" vs "transcription")
                for key, weight in bag.items():
                    if (len(key) >= 4 and (key.startswith(tok) or tok.startswith(key))):
                        best = max(best, 0.7 * weight * self.idf.get(key, 0.0))
            for alt in expansions(tok):
                best = max(best, 0.6 * bag.get(alt, 0.0) * self.idf.get(alt, 0.0))
            if best > 0:
                hits += 1
            total += best
        if qtoks and hits == len(qtoks):
            total *= 1.5
        return total, hits

    def search(self, query: str, keep: Callable[[object], bool] | None = None, limit: int = 10, tiebreak: Callable[[object], float] | None = None) -> list[tuple[object, float]]:
        qtoks = query_tokens(query)
        scored = []
        for i, doc in enumerate(self.docs):
            if keep and not keep(doc):
                continue
            if not qtoks:
                scored.append((doc, 0.0, 0))
                continue
            s, hits = self.score(i, qtoks)
            if s > 0:
                scored.append((doc, s, hits))
        scored.sort(key=lambda x: (-x[1], -(tiebreak(x[0]) if tiebreak else 0)))
        return [(d, round(s, 3)) for d, s, _ in scored[:limit]]
