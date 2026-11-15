"""Hybrid retrieval: a lexical index beside the vector search, merged and reranked.

A vector search finds what a question means, but it's weak on what a question names: a project, a sheet, a
code section, a number. A lexical search is the reverse. Each gives a candidate list, reciprocal rank fusion
merges them, and a rerank then prefers passages that hold the question's own terms, or whose file is the
project the question names.

Everything here is plain Python over the payloads already in the store. It needs no new service, and it doesn't
change the collection.
"""
from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Iterable, Optional

_WORD = re.compile(r"[a-z0-9]+")
_ANY_CASE_WORD = re.compile(r"[A-Za-z0-9]+")
_STOP = frozenset("""a about above after all also am an and any are as at be been being but by can could did do does
for from had has have how i if in into is it its may me might must my need needs no not of on or our shall should so
some than that the their them then there these they this to too up us was we were what when where which who whom why
will with would you your say says said
archive document documents file files require requires required requirement requirements specify specifies specified
mention mentions mentioned state states stated""".split())


# Those last two lines are how a question asks, not what it's about. "Requirements" is rare enough to weigh heavily,
# so it would pull in any note saying "per code requirements", whatever the question is after.


def stem(word: str) -> str:
    """Just enough to match a plural to its singular, without touching numbers or short sheet codes."""
    if len(word) > 4 and not word[0].isdigit():
        if word.endswith("ies"):
            return word[:-3] + "y"
        if word.endswith("s") and not word.endswith(("ss", "us", "is")):
            return word[:-1]
    return word


def tokens(text: str) -> list[str]:
    """Lowercased terms. Thousands separators are closed up, so 4,348 and 4348 are one term."""
    text = re.sub(r"(?<=\d),(?=\d{3}\b)", "", (text or "").lower())
    return [stem(w) for w in _WORD.findall(text)]


def query_terms(query: str) -> list[str]:
    """The question's terms, in order and once each, without the words every question has."""
    return list(dict.fromkeys(t for t in tokens(query) if t not in _STOP))


@dataclass(frozen=True)
class Doc:
    id: object
    text: str
    name: str


class LexicalIndex:
    """BM25 over passage text, with a passage's file path counted as a short field of its own."""

    K1 = 1.2
    B = 0.75
    NAME_WEIGHT = 2.0

    def __init__(self, docs: Iterable[Doc]):
        self.docs = list(docs)
        self.body: list[Counter] = []
        self.name: list[set] = []
        self.postings: dict[str, list[int]] = defaultdict(list)
        self.df: Counter = Counter()
        total = 0
        for i, doc in enumerate(self.docs):
            body, name = Counter(tokens(doc.text)), set(tokens(doc.name))
            self.body.append(body)
            self.name.append(name)
            total += sum(body.values())
            for term in set(body) | name:
                self.postings[term].append(i)
                self.df[term] += 1
        self.avg_len = total / len(self.docs) if self.docs else 0.0

    def __len__(self) -> int:
        return len(self.docs)

    def idf(self, term: str) -> float:
        n, df = len(self.docs), self.df.get(term, 0)
        return math.log(1 + (n - df + 0.5) / (df + 0.5))

    def search(self, query: str, k: int = 50, within: Optional[set] = None) -> list[tuple[int, float]]:
        scores: dict[int, float] = defaultdict(float)
        for term in query_terms(query):
            idf = self.idf(term)
            for i in self.postings.get(term, ()):
                if within is not None and i not in within:
                    continue
                tf = self.body[i].get(term, 0)
                length = sum(self.body[i].values())
                norm = self.K1 * (1 - self.B + self.B * length / (self.avg_len or 1))
                score = tf * (self.K1 + 1) / (tf + norm) if tf else 0.0
                if term in self.name[i]:
                    score += self.NAME_WEIGHT
                scores[i] += idf * score
        return sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))[:k]

    def named_docs(self, query: str, max_share: float = 0.15) -> set[int]:
        """Passages from a file the question names: its path holds one of the question's terms, and a term that
        few paths hold, so "Kestrelmoor" counts and "plans" doesn't."""
        out: set[int] = set()
        for term in query_terms(query):
            holders = {i for i in self.postings.get(term, ()) if term in self.name[i]}
            if holders and len(holders) <= max_share * len(self.docs):
                out |= holders
        return out

    def project_terms(self, query: str, max_share: float = 0.15, max_users: float = 0.12) -> set[str]:
        """What each project named in the question must be matched on. A term looks like part of a name when it's
        rare overall, not too many files hold it in their path, and a good share of the passages using it are in
        those files. Other documents do mention a project, so for a capitalized word that share is 20%: real project
        names measured 24% to 44%. Lowercase, it takes a clear majority, because "windows" sits at 21% and is no project.
        If in doubt nothing is narrowed, which is the safe way to be wrong. Adjacent ones are one name, matched on its
        rarest word."""
        out: set[str] = set()
        run: list[str] = []

        def close() -> None:
            if run:
                out.add(min(run, key=lambda t: len(self.postings[t])))
                run.clear()

        # With the small words, which end a name: "Varrow Way and Selvarin" is two. A sentence's first word is capitalized anyway.
        for n, word in enumerate(_ANY_CASE_WORD.findall(query or "")):
            term = stem(word.lower())
            users = self.postings.get(term, ()) if term not in _STOP else ()
            named = sum(1 for i in users if term in self.name[i])
            min_named = 0.2 if n and word[0].isupper() else 0.5
            if named and named <= max_share * len(self.docs) and named / len(users) >= min_named \
                    and len(users) <= max_users * len(self.docs):
                run.append(term)
            else:
                close()
        close()
        return out

    def names_any(self, i: int, terms: set[str]) -> bool:
        return any(t in self.name[i] or self.body[i].get(t) for t in terms)

    def _densest(self, query: str, text: str, size: int) -> int:
        """Where the question's terms sit closest together. Terms naming the project don't count, because a whole
        file is about its project."""
        wanted = set(query_terms(query)) - self.project_terms(query)
        words = [(m.start(), stem(m.group(0))) for m in _WORD.finditer(text.lower())]
        best, best_weight, left, inside = 0, 0.0, 0, Counter()
        for start, word in words:
            if word in wanted:
                inside[word] += 1
            while start - words[left][0] > size:
                if words[left][1] in wanted:
                    inside[words[left][1]] -= 1
                left += 1
            weight = sum(self.idf(w) for w, n in inside.items() if n > 0)
            if weight > best_weight:
                best, best_weight = words[left][0], weight
        return best

    def best_window(self, query: str, text: str, size: int) -> str:
        """The stretch of a passage holding most of the question's terms. A sheet's notes can run to a thousand
        characters, so its answer is often nowhere near the start."""
        flat = " ".join(text.split())
        if len(flat) <= size:
            return flat
        return flat[self._densest(query, flat, size):][:size]

    def coverage(self, query: str, i: int, known_only: bool = False) -> tuple[float, float, float]:
        """How much of the question this passage holds, weighted so a rare term counts for more than a common
        one: in its text or file path, in its file path alone, and as phrases of adjacent terms.

        ``known_only`` measures the share over the question's terms that occur SOMEWHERE in this collection. A
        term no passage and no file name holds has the highest rarity weight there is, and counts against every
        passage alike, so it cannot tell one passage from another. In a conversation's own upload that term is
        usually the user's word for the document itself ("the ROM", "the proposal", "the report")."""
        terms = query_terms(query)
        if known_only:
            terms = [t for t in terms if self.df.get(t, 0) > 0]
        weights = {t: self.idf(t) for t in terms}
        whole = sum(weights.values()) or 1.0
        held = sum(w for t, w in weights.items() if self.body[i].get(t) or t in self.name[i])
        named = sum(w for t, w in weights.items() if t in self.name[i])
        text = " ".join(tokens(self.docs[i].text))
        pairs = [f"{a} {b}" for a, b in zip(terms, terms[1:])]
        phrased = sum(1 for p in pairs if p in text) / len(pairs) if pairs else 0.0
        return held / whole, named / whole, phrased


def reciprocal_rank_fusion(*rankings: list, k: int = 60) -> dict:
    merged: dict = defaultdict(float)
    for ranking in rankings:
        for rank, key in enumerate(ranking, start=1):
            merged[key] += 1.0 / (k + rank)
    return merged


def hybrid_rank(query: str, dense: list[tuple[int, float]], index: LexicalIndex, *, pool: int = 50,
                named_dense: Optional[list[tuple[int, float]]] = None, within: Optional[set] = None,
                weights: Optional[dict] = None, known_only: bool = False) -> list[dict]:
    """Merge a dense list of (doc index, cosine) with the lexical list, and rerank the merged candidates.

    `named_dense` is the same vector search limited to named_docs(query). It finds a passage deep inside the
    project a question names, which a search of the whole corpus ranks far below other projects' passages. `within`
    limits every list to those passages, so other projects' can't use up the places."""
    w = {"rrf": 1.0, "held": 0.6, "named": 0.5, "phrased": 0.25, **(weights or {})}
    lexical = index.search(query, k=pool, within=within)
    if within is not None:
        dense = [(i, score) for i, score in dense if i in within]
    named_dense = named_dense or []
    fused = reciprocal_rank_fusion([i for i, _ in dense[:pool]], [i for i, _ in lexical],
                                   [i for i, _ in named_dense[:pool]])
    if not fused:
        return []
    top = max(fused.values())
    cosine = {**dict(named_dense), **dict(dense)}
    bm25 = dict(lexical)
    out = []
    for i, rrf in fused.items():
        held, named, phrased = index.coverage(query, i, known_only=known_only)
        out.append({"i": i, "score": w["rrf"] * rrf / top + w["held"] * held + w["named"] * named + w["phrased"] * phrased,
                    "cosine": cosine.get(i), "bm25": bm25.get(i, 0.0), "held": held, "named": named, "phrased": phrased})
    out.sort(key=lambda r: (-r["score"], r["i"]))
    return out
