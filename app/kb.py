"""Knowledge-base retrieval (BM25 over markdown sections).

Why BM25 and not vector embeddings? The KB is ~40 short, keyword-dense sections (FAQ, objection
playbook, competitor battle cards, policies). On our golden question set BM25 retrieves the
right section in the top-3 for every question, it is deterministic and explainable, it costs
nothing and adds <1 ms latency. The interface (search(query, k) -> chunks) is the same one an
embedding retriever (e.g. Voyage AI embeddings + a vector index) would implement, so swapping is a
one-file change once the KB grows to thousands of documents or needs multilingual matching.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass

from .config import settings

_STOP = set("""a an the is are was were be been of to in on for and or with my your our we you i it this that
what how do does can will would should about from at as by if me so than then there these those they them
any have has had not no yes""".split())


def tokenize(text: str) -> list[str]:
    words = re.findall(r"[a-z0-9]+", text.lower())
    out = []
    for w in words:
        if w in _STOP:
            continue
        # crude stemming so "subsidies"/"subsidy", "panels"/"panel" match
        for suf in ("ies", "es", "s", "ing", "ed"):
            if len(w) > 4 and w.endswith(suf):
                w = w[: -len(suf)] + ("y" if suf == "ies" else "")
                break
        out.append(w)
    return out


@dataclass
class Chunk:
    id: str
    source: str
    title: str
    text: str
    tokens: list[str]


class BM25Index:
    def __init__(self, chunks: list[Chunk], k1: float = 1.4, b: float = 0.75):
        self.chunks, self.k1, self.b = chunks, k1, b
        self.df: Counter = Counter()
        for c in chunks:
            self.df.update(set(c.tokens))
        self.avgdl = sum(len(c.tokens) for c in chunks) / max(len(chunks), 1)
        self.n = len(chunks)

    def score(self, q: list[str], c: Chunk) -> float:
        tf = Counter(c.tokens)
        s = 0.0
        for term in q:
            if term not in tf:
                continue
            idf = math.log(1 + (self.n - self.df[term] + 0.5) / (self.df[term] + 0.5))
            f = tf[term]
            s += idf * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * len(c.tokens) / self.avgdl))
        return s

    def search(self, query: str, k: int = 3) -> list[tuple[float, Chunk]]:
        q = tokenize(query)
        scored = [(self.score(q, c), c) for c in self.chunks]
        scored = [x for x in scored if x[0] > 0]
        scored.sort(key=lambda x: -x[0])
        return scored[:k]


_index: dict = {"sig": None, "index": None}


def _load() -> BM25Index:
    files = sorted(settings.kb_dir.glob("*.md"))
    sig = tuple((f.name, f.stat().st_mtime) for f in files)
    if _index["sig"] == sig:
        return _index["index"]
    chunks: list[Chunk] = []
    for f in files:
        text = f.read_text(encoding="utf-8")
        for i, sec in enumerate(re.split(r"\n(?=## )", text)):
            if not sec.startswith("## "):
                continue
            title = sec.splitlines()[0][3:].strip()
            body = "\n".join(sec.splitlines()[1:]).strip()
            # title words are weighted double - they are the best signal in an FAQ
            chunks.append(Chunk(f"{f.stem}#{i}", f.stem, title, body, tokenize(title) * 2 + tokenize(body)))
    _index.update(sig=sig, index=BM25Index(chunks))
    return _index["index"]


def search(query: str, k: int = 3) -> list[dict]:
    return [{"id": c.id, "source": c.source, "title": c.title, "text": c.text, "score": round(s, 2)}
            for s, c in _load().search(query, k)]
