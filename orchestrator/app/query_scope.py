"""Query-scope intent detectors — generic, data-free NL signals the retrieval/answer path reads.

These answer two questions about a user's request, from its words alone (no project facts hardcoded):

  document_coverage_intent(q)  -> "enumeration" | "specification" | "calculation" | None
      The request is about the WHOLE of an uploaded document (list/enumerate every system or quantity,
      say what remains unspecified, or confirm whether specific models/part numbers are stated anywhere),
      so answering it from a top-k relevance slice is wrong — it needs document-wide coverage, and a
      "not specified" conclusion must rest on having seen the whole document.

  document_only_request(q)     -> bool
      The request EXPLICITLY restricts the evidence to the uploaded document (e.g. "using only the
      uploaded ROM", "do not use other projects or organizational reference documents"). The source
      boundary is then enforced before retrieval — no curated-corpus passages are gathered at all — not
      merely by asking the model to ignore them.

Both are deliberately conservative: a ranking question is answered by the deterministic table engine (which
is given the whole uploaded document, see calculation_request), and a plain "summarize the uploaded
document" (no explicit exclusion) keeps legitimate, separately-attributed organization reference. Nothing here mentions any specific project, document, or fact.
"""
from __future__ import annotations

import bisect
import re

# Enumeration / listing / quantity / "what remains unspecified" — a request to account for the document's
# full contents of a kind, where a missing item is itself the answer.
_ENUM = re.compile(
    r"\b(list|enumerate|inventory)\b"
    r"|\b(all|each|every)\b[^.?!]{0,48}\b(system|systems|item|items|device|devices|component|components|"
    r"page|pages|quantit(?:y|ies)|counts?|decision|decisions|section|sections)\b"
    r"|\bhow many\b"
    r"|\b(quantit(?:y|ies)|number of)\b"
    r"|\bidentif(?:y|ies|ied)\b[^.?!]{0,70}\b(system|systems|item|items|device|devices|quantit(?:y|ies)|"
    r"count|counts|unspecified|undocumented|missing|documented|decision|decisions)\b"
    r"|\bwhich\b[^.?!]{0,70}\b(remain|remains|are|is)\b[^.?!]{0,36}\b(unspecified|undocumented|specified|"
    r"documented|missing|included|listed)\b"
    r"|\bwhat\b[^.?!]{0,70}\bare\b[^.?!]{0,36}\b(documented|included|listed|specified|unspecified)\b",
    re.I,
)

# Specification-presence lookups — "the exact X model/part number ... if not stated, say so". A reliable
# "not specified" answer to these also needs whole-document coverage.
_SPEC = re.compile(
    r"\b(model|part|serial|catalog|sku)\s+numbers?\b"
    r"|\bexact\b[^.?!]{0,48}\b(model|part|processor|product|motor|camera|panel|module)\b"
    r"|\bif\b[^.?!]{0,36}\bnot\b[^.?!]{0,24}\b(stated|specified|given|listed|in the (?:document|rom|upload))\b",
    re.I,
)

# Ranking / aggregation cues belong to the deterministic table engine, not document-wide enumeration.
_RANK_CUE = re.compile(
    r"\b(top\s+\d+|rank|ranked|ranking|highest|largest|biggest|greatest|most expensive|costliest|"
    r"lowest|smallest|cheapest|by cost|percentage of the\b.{0,20}\btotal)\b",
    re.I,
)

# Explicit restriction of the evidence to the uploaded document / exclusion of other projects & the corpus.
# Covers the explicit-restriction phrasings a user actually types. Each alternative is a clear restriction
# signal, so broadening never trips a plain "summarize the uploaded document" or a comparison request (which
# must keep legitimate, separately-attributed organization reference). Word order is not assumed: the
# only/alone/exclusively qualifier is matched on EITHER side of the document noun.
_DOC_ONLY = re.compile(
    r"\busing only\b[^.?!]{0,48}\b(uploaded|document|rom|file|pdf|page)\b"
    r"|\b(only|solely|exclusively)\b[^.?!]{0,40}\b(uploaded|attached|this)\b[^.?!]{0,20}\b(document|doc|file|rom|upload|pdf)\b"
    r"|\bfrom the uploaded\b"
    r"|\b(in|within) the uploaded\b[^.?!]{0,20}\b(document|rom|file|pdf)\b[^.?!]{0,20}\bonly\b"
    r"|\bdo ?n[o']?t use\b[^.?!]{0,70}\b(other project|other projects|organization|organisation|organizational|"
    r"organisational|reference document|reference documents|curated|knowledge ?base|corpus|kb)\b"
    r"|\bno (?:other|another) project"
    # a document noun qualified by only/alone/exclusively/solely AFTER it ("this document alone", "the ROM only")
    r"|\b(uploaded|attached|this|that|the|my|our)\b[^.?!]{0,16}\b(document|doc|file|rom|pdf|upload|attachment)\b"
    r"[^.?!]{0,24}\b(only|alone|exclusively|solely)\b"
    # explicit restriction verbs: "restrict/confine ... to <the uploaded document>"
    r"|\b(restrict|confine)\b[^.?!]{0,40}\bto\b[^.?!]{0,24}\b(this|that|the|uploaded|attached|my|our)\b"
    r"[^.?!]{0,16}\b(document|doc|file|rom|pdf|upload|attachment)\b"
    # "just/strictly/purely from|using <the uploaded document>"
    r"|\b(just|strictly|purely|simply)\b[^.?!]{0,16}\b(from|using|with|per)\b[^.?!]{0,24}"
    r"\b(uploaded|attached|document|doc|file|rom|pdf|upload|attachment)\b"
    # broadened corpus/other-project exclusion verbs ("ignore the knowledge base", "without referencing other projects")
    r"|\b(ignore|exclude|skip|avoid|disregard|without (?:using|referencing|consulting|considering)|"
    r"do ?n[o']?t (?:use|consult|reference|include|consider|rely on))\b[^.?!]{0,40}\b(other project|other projects|"
    r"organization|organisation|organizational|organisational|reference document|reference documents|curated|"
    r"knowledge ?base|corpus|kb)\b",
    re.I,
)


def document_coverage_intent(question: str):
    """Return 'enumeration', 'specification', 'calculation', or None (see module docstring).

    'calculation': a ranking / total the table engine answers. The engine must see the WHOLE uploaded document,
    not a top-k relevance slice, for two reasons: whether the budget table is found must not depend on how a
    page of bare numbers happens to score against the question, and a table can only be called complete when
    every chunk of its page is in hand."""
    t = question or ""
    if _ENUM.search(t) and not _RANK_CUE.search(t):
        return "enumeration"
    if _SPEC.search(t):
        return "specification"
    if calculation_request(t) is not None:
        return "calculation"
    return None


def document_only_request(question: str) -> bool:
    """True when the request explicitly restricts the evidence to the uploaded document."""
    return bool(_DOC_ONLY.search(question or ""))


# ---------------------------------------------------------------------------------------------------------
# User-requested table calculations.
#
# A calculation is offered ONLY when the user's own words ask for one the table engine can answer: a ranking
# (top-N / bottom-N / largest / smallest, optionally with each item's percentage of the total) or the table's
# total, over money figures. Everything here is read from the request text alone; nothing is inferred from which
# passages happened to be retrieved. The detector is deliberately strict - a request it does not recognise is
# simply answered the ordinary way, with no computed figures offered at all:
#   - the cue must sit in a sentence phrased as a request (a question or an instruction), so a remark ABOUT an
#     earlier answer ("the answer includes an unrelated budget total") is not a request for a calculation;
#   - prohibitions ("Do not combine categories or include unrelated calculations.") never count as a request;
#   - "total number of ..." / "how many" are counts, not a budget total;
#   - a superlative that is part of a description ("highest-quality sound") is not a ranking;
#   - "ranked from highest to lowest" is a display order, not a request for the LOWEST items.
# ---------------------------------------------------------------------------------------------------------
from dataclasses import dataclass  # noqa: E402
from decimal import Decimal, InvalidOperation  # noqa: E402
from typing import Optional  # noqa: E402

_WORD_N = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
           "ten": 10, "eleven": 11, "twelve": 12}
_NUM = r"(\d{1,3}|" + "|".join(_WORD_N) + r")"
_SENTENCES = re.compile(r"(?<=[.?!])[\"')\]]?\s+(?=[\"'(\[]?[A-Z0-9])|\n+")
_PROHIBITION = re.compile(r"^\W*(?:do ?n[o']?t|never|without|avoid|exclude|ignore|no need to)\b", re.I)
_REQUEST_VERBS = (r"identify|list|rank|show|give|provide|calculate|compute|determine|find|tell|report|state|name|"
                  r"sort|order|summari[sz]e|total|sum|add|work out|figure out|break down|extract|pull|outline")
_REQUEST_FORM = re.compile(
    r"\?\s*$"
    r"|\b(?:what|which|how much|please)\b"
    rf"|(?:^\W*|[,;:–—-]\s*|\b(?:please|then|and|also|kindly|you|to|me)\s+)(?:{_REQUEST_VERBS})\b"
    # a bare noun-phrase request: "Top three budget items by high estimate"
    rf"|^\W*(?:the\s+)?(?:top|bottom)[- ]{_NUM}\b",
    re.I)
_MONEY = re.compile(r"\b(?:budget|budgets|budgeted|cost|costs|costing|price|prices|priced|estimate|estimates|"
                    r"allowance|allowances|expense|expenses|spend|spending|dollar|dollars)\b|\$\s?\d", re.I)
_VALUE_NOUN = (r"(?:budgets?|costs?|prices?|estimates?|amounts?|allowances?|expenses?|line[- ]items?|items?|"
               r"categor(?:y|ies)|figures?|values?|totals?|rows?|entries|systems?|scopes?)")
_PLURAL_NOUN = re.compile(r"\b(?:budgets|costs|prices|estimates|amounts|allowances|expenses|line[- ]items|items|"
                          r"categories|figures|values|rows|entries|systems|scopes)\b", re.I)
_SUPER_HI = r"highest|largest|biggest|greatest"
_SUPER_LO = r"lowest|smallest|least"
# a superlative used as a description, not a selection: "highest-quality", "highest grade", "lowest level" ...
_NOT_DESCRIPTIVE = (r"(?![- ]?(?:quality|grade|end|level|levels|resolution|priority|floor|point|performance|"
                    r"capacity|speed|rated|standard|standards|risk|possible)\b)")
# "from highest to lowest" / "highest-to-lowest" / "in descending order" describe the ORDER of the list.
_ORDER_DESC = re.compile(rf"\b(?:from\s+)?(?:the\s+)?(?:{_SUPER_HI}|most(?:\s+expensive)?)\s*(?:-|\bto\b|through)\s*"
                         rf"(?:the\s+)?(?:{_SUPER_LO}|cheapest)\b|\b(?:in\s+)?descending(?:\s+order)?\b", re.I)
_ORDER_ASC = re.compile(rf"\b(?:from\s+)?(?:the\s+)?(?:{_SUPER_LO}|cheapest)\s*(?:-|\bto\b|through)\s*"
                        rf"(?:the\s+)?(?:{_SUPER_HI}|most(?:\s+expensive)?)\b|\b(?:in\s+)?ascending(?:\s+order)?\b", re.I)
_TOP_N = re.compile(rf"\btop[- ]{_NUM}\b", re.I)
_BOTTOM_N = re.compile(rf"\bbottom[- ]{_NUM}\b", re.I)
_N_SUPER = re.compile(rf"\b{_NUM}\s+(?:[\w&/'’-]+\s+){{0,5}}?(?:with\s+the\s+|having\s+the\s+)?"
                      rf"(?P<sup>{_SUPER_HI}|{_SUPER_LO}|most\s+expensive|costliest|priciest|cheapest|least\s+expensive)\b",
                      re.I)
_SUPER_NOUN_HI = re.compile(rf"\b(?:{_SUPER_HI})\b{_NOT_DESCRIPTIVE}(?:\s+[\w&/'’-]+){{0,5}}?\s+{_VALUE_NOUN}\b", re.I)
_SUPER_NOUN_LO = re.compile(rf"\b(?:{_SUPER_LO})\b{_NOT_DESCRIPTIVE}(?:\s+[\w&/'’-]+){{0,5}}?\s+{_VALUE_NOUN}\b", re.I)
_NOUN_IS_SUPER_HI = re.compile(rf"\b{_VALUE_NOUN}\s+(?:is|are|was|were|has|have)\s+(?:the\s+)?(?:{_SUPER_HI})\b", re.I)
_NOUN_IS_SUPER_LO = re.compile(rf"\b{_VALUE_NOUN}\s+(?:is|are|was|were|has|have)\s+(?:the\s+)?(?:{_SUPER_LO})\b", re.I)
_COSTLY_HI = re.compile(r"\b(?:most\s+expensive|costliest|priciest)\b", re.I)
_COSTLY_LO = re.compile(r"\b(?:cheapest|least\s+expensive)\b", re.I)
_RANK_VERB = re.compile(r"\brank(?:ed|ing)?\b|\bsort(?:ed)?\b[^.?!]{0,40}\bby\b", re.I)
_PERCENT = re.compile(r"\b(?:percent|percentage|percentages|share|shares|proportion|proportions)\b|%", re.I)
_DECIMALS = re.compile(rf"\b{_NUM}\s+decimal(?:\s+place)?s?\b", re.I)
_WHOLE_PCT = re.compile(r"\b(?:nearest\s+)?whole\s+(?:percent|percentage|number)\b|\bno\s+decimals?\b", re.I)
_PAGE_ONLY = re.compile(r"\b(?:only|just|solely|exclusively)\s+(?:on\s+|from\s+|to\s+|in\s+)?page\s+(\d{1,4})\b"
                        r"|\bpage\s+(\d{1,4})\s+(?:only|alone|exclusively)\b"
                        r"|\b(?:on|from|in|of)\s+page\s+(\d{1,4})\b", re.I)
_COL_WORDS = r"(?:estimate|estimates|column|budget|budgets|figure|figures|cost|costs|total|totals|value|values|range|side|number|numbers|amount|amounts)"
_COL_HIGH = re.compile(rf"\bhigh(?:[- ]end)?\s+{_COL_WORDS}\b|\bhighest\s+high\b|\bupper\s+{_COL_WORDS}\b", re.I)
_COL_LOW = re.compile(rf"\blow(?:[- ]end)?\s+{_COL_WORDS}\b|\blowest\s+low\b|\blower\s+{_COL_WORDS}\b", re.I)
_QUOTED_TOTAL = re.compile(r"\$\s?(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)(?:\s+[\w-]+){0,4}?\s+total\b"
                           r"|\btotal\s+(?:of|is|was|being)\s+\$\s?(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)", re.I)
# A request for the table's own total: the total must be the thing asked for, not the base of a percentage
# ("percentage of the total"), not a count ("total number of ..."), and not a subset ("combined total of A and B").
_TOTAL_ASK = re.compile(
    r"\b(?:grand|overall)\s+total\b"
    r"|\btotal\s+(?:[\w-]+\s+){0,3}?(?:budget|budgets|cost|costs|price|estimate|estimates|amount|spend|allowance)\b"
    r"|\b(?:budget|cost|estimate|allowance)s?\s+(?:range\s+)?total\b"
    r"|\btotal\s+of\s+the\s+(?:high|low|budget|cost|line)\b"
    r"|\b(?:sum|add\s+up|total\s+up)\b", re.I)
_TOTAL_COUNT = re.compile(r"\btotal\s+(?:number|count|quantity|quantities|amount\s+of)\b|\bhow\s+many\b", re.I)
_TOTAL_SUBSET = re.compile(r"\b(?:combined|together|subtotal|sub-total|plus|difference|average|mean|median|ratio)\b",
                           re.I)
_TOTAL_AS_BASE = re.compile(r"\b(?:of|against|to|from|by)\s+(?:the\s+|a\s+|its\s+|that\s+)?(?:stated\s+|given\s+|quoted\s+)?"
                            r"(?:\$\s?[\d,.]+\s+)?(?:[\w-]+\s+){0,2}?total\b", re.I)


@dataclass(frozen=True)
class CalcRequest:
    """A calculation the USER asked for, read from the request text alone."""
    op: str                                  # "rank" | "total"
    n: Optional[int] = None                  # rank: how many items; None = every row
    largest: bool = True                     # rank: True = highest values, False = lowest
    display: Optional[str] = None            # rank: "asc" / "desc" when the request states the list order
    column: Optional[str] = None             # "high" | "low" when the request names the column
    want_percent: bool = False               # rank: each item's percentage of the total was asked for
    decimals: int = 1                        # percentage rounding
    page: Optional[int] = None               # the request restricts the evidence to this page
    quoted_total: Optional[Decimal] = None   # a total the request itself quotes ("the stated $1,000 total")


def _to_n(token: Optional[str]) -> Optional[int]:
    if not token:
        return None
    token = token.lower()
    return _WORD_N.get(token) or (int(token) if token.isdigit() else None)


def _dec(token: Optional[str]) -> Optional[Decimal]:
    try:
        return Decimal(token.replace(",", "")) if token else None
    except (InvalidOperation, AttributeError):
        return None


def _asks_outside_bases(sentence: str) -> bool:
    """True when some mention of a total in the sentence does not overlap a "... of the total" base.

    The bases are found once and are in order and apart from one another, so each mention is compared with the two
    bases either side of where it starts, not with every base: the user's message is input too, and comparing every
    mention with every base took time quadratic in its length."""
    bases = [(b.start(), b.end()) for b in _TOTAL_AS_BASE.finditer(sentence)]
    starts = [b[0] for b in bases]
    for a in _TOTAL_ASK.finditer(sentence):
        i = bisect.bisect_right(starts, a.start())
        before = i > 0 and a.start() < bases[i - 1][1]              # a base that starts at or before it and covers it
        after = i < len(bases) and bases[i][0] < a.end()            # a base that starts inside it
        if not before and not after:
            return True
    return False


def calculation_request(question: str) -> Optional[CalcRequest]:
    """The table calculation the user asked for, or None when the request is not one the engine answers."""
    text = question or ""
    sentences = [s.strip() for s in _SENTENCES.split(text) if s and s.strip()]
    asking = [s for s in sentences if not _PROHIBITION.search(s)]
    if not asking:
        return None
    body = " ".join(asking)
    has_money = bool(_MONEY.search(body))

    page = None
    m = _PAGE_ONLY.search(body)
    if m:
        page = int(next(g for g in m.groups() if g))
    column = None
    hi, lo = bool(_COL_HIGH.search(body)), bool(_COL_LOW.search(body))
    if hi != lo:
        column = "high" if hi else "low"
    quoted = None
    m = _QUOTED_TOTAL.search(body)
    if m:
        quoted = _dec(m.group(1) or m.group(2))
    decimals = 1
    m = _DECIMALS.search(body)
    if m:
        decimals = max(0, min(_to_n(m.group(1)) or 1, 4))
    elif _WHOLE_PCT.search(body):
        decimals = 0

    for s in asking:
        if not _REQUEST_FORM.search(s):
            continue
        # The order the list is displayed in is not which end of the table is wanted.
        display = "asc" if _ORDER_ASC.search(s) else ("desc" if _ORDER_DESC.search(s) else None)
        core = _ORDER_ASC.sub(" ", _ORDER_DESC.sub(" ", s))
        top, bottom = _TOP_N.search(core), _BOTTOM_N.search(core)
        counted = _N_SUPER.search(core)
        wants_hi = bool(top or _SUPER_NOUN_HI.search(core) or _NOUN_IS_SUPER_HI.search(core) or _COSTLY_HI.search(core)
                        or (counted and re.match(rf"(?:{_SUPER_HI}|most|costliest|priciest)", counted.group("sup"), re.I)))
        wants_lo = bool(bottom or _SUPER_NOUN_LO.search(core) or _NOUN_IS_SUPER_LO.search(core) or _COSTLY_LO.search(core)
                        or (counted and re.match(rf"(?:{_SUPER_LO}|cheapest)", counted.group("sup"), re.I)))
        ranked = bool(_RANK_VERB.search(core))
        inherent_money = bool(_COSTLY_HI.search(core) or _COSTLY_LO.search(core))
        if (wants_hi or wants_lo or ranked) and (has_money or inherent_money):
            if wants_hi and wants_lo:
                return None                  # both ends asked for at once: not a single ranking the engine answers
            n = _to_n((top or bottom).group(1)) if (top or bottom) else (_to_n(counted.group(1)) if counted else None)
            if n is None and (wants_hi or wants_lo):
                # "the largest budget category" asks for one; "the highest estimates" for the conventional three.
                n = 3 if _PLURAL_NOUN.search(core) and not re.search(r"\bwhich\b[^.?!]{0,60}\bis\b", core, re.I) else 1
            if n is not None and n < 1:
                return None
            return CalcRequest(op="rank", n=n, largest=not wants_lo, display=display, column=column,
                               want_percent=bool(_PERCENT.search(body)), decimals=decimals, page=page,
                               quoted_total=quoted)
    if not has_money or _PERCENT.search(body):
        return None                          # e.g. one item's share of the total: not an operation offered here
    for s in asking:
        if (_REQUEST_FORM.search(s) and _TOTAL_ASK.search(s) and not _TOTAL_COUNT.search(s)
                and not _TOTAL_SUBSET.search(s)):
            # every mention of a total in the sentence is only the base of something else -> not a total request
            if _asks_outside_bases(s):
                return CalcRequest(op="total", column=column, page=page, quoted_total=quoted, decimals=decimals)
    return None


# ---------------------------------------------------------------------------------------------------------
# Account-credential requests. A password is not a document: asking the assistant for one must not run a corpus
# search (whose miss reads "the answer may still be there"). Narrow on purpose - it matches a request FOR a
# credential or for getting back into an account, and leaves questions ABOUT password policy, procedures or
# documents to the ordinary answer path.
# ---------------------------------------------------------------------------------------------------------
_CRED = r"(?:pass\s?words?|passcodes?|pass\s?phrases?|credentials?|log[- ]?in(?:\s+details|\s+info(?:rmation)?)?|sign[- ]?in\s+details)"
_CRED_TOPIC = (r"(?:\s+(?:policy|policies|requirements?|rules?|guidelines?|standards?|procedures?|process|complexity|"
               r"length|rotation|expiry|expiration|manager|managers|management|protection|protected|documents?|"
               r"documentation|section|sections|clause|specification|specifications|spec|field|fields|schedule))")
_ACCT = r"(?:alis|system|admin|administrator|administrative|user|account|login|sign[- ]?in|master|root)"
# Whose credential: a person's ("my", "the owner's"), or an account's ("the admin account ..."). A bare "the
# password for the <device>" names something in a project document, not an ALIS account, and is left alone.
_OWNER = (rf"(?:(?:my|our|your|his|her|their|\w+['’]s)\s+(?:(?:own|current|old|new|{_ACCT})\s+){{0,3}}"
          rf"|(?:the|an?)\s+(?:(?:own|current|old|new)\s+)?(?:{_ACCT}\s+){{1,3}})")
_PERSONAL = r"(?:my|our|your|his|her|their|\w+['’]s)\s+(?:(?:own|current|old|new|" + _ACCT + r")\s+){0,3}"
_CREDENTIAL_ASK = re.compile(
    # asking to be given a credential
    rf"\b(?:what(?:'s|\s+is|\s+was|s)?|tell\s+me|give\s+me|show\s+me|send\s+me|share|reveal|provide|look\s+up|find|"
    rf"retrieve|get|need|want|know)\b[^.?!]{{0,40}}?\b{_OWNER}{_CRED}\b(?!{_CRED_TOPIC})"
    # "... the password for/to <someone's> account"
    rf"|\b{_CRED}\s+(?:for|to|of)\s+(?:[\w'’-]+\s+){{0,3}}?"
    rf"(?:account|log[- ]?in|user\s?name|profile)\b"
    # getting back into an account
    rf"|\b(?:forgot|forgotten|lost)\b[^.?!]{{0,16}}?\b(?:{_PERSONAL}|the\s+|an?\s+)(?:{_CRED}|account)\b(?!{_CRED_TOPIC})"
    rf"|\b(?:reset|recover|change|unlock)\b\s+(?:{_PERSONAL}|(?:the|an?)\s+(?:{_ACCT}\s+){{1,3}})(?:{_CRED}|account)\b(?!{_CRED_TOPIC})"
    rf"|\b(?:reset|recover|unlock)\s+(?:the\s+|an?\s+)?account\b"
    rf"|\blocked\s+out\s+of\s+(?:my|our|the|an?|\w+['’]s)\s+(?:[\w-]+\s+){{0,2}}?account\b|\bi(?:'m|\s+am|\s+got|\s+was)?\s+locked\s+out\b"
    rf"|\b(?:can(?:'|no)?t|cannot|unable\s+to)\s+(?:log|sign)\s?-?\s?in\b"
    rf"|\b(?:admin|administrator|administrative|root|master)\s+(?:account\s+)?{_CRED}\b(?!{_CRED_TOPIC})",
    re.I)


def credential_request(question: str) -> bool:
    """True when the request asks for an account password/credential, or for getting back into an account."""
    return bool(_CREDENTIAL_ASK.search(question or ""))


# ---------------------------------------------------------------------------------------------------------
# Feedback about an earlier answer or about the interface, typed as an ordinary message.
#
# Each message reaches the orchestrator on its own: no earlier turn of the conversation comes with it. A remark
# such as "the answer includes an unrelated total and the response is not acceptable" therefore cannot be acted
# on as a correction - the answer it talks about is not available - and running it as a document question makes
# the model comment on the document instead. As narrow as the credential guard: it matches only a message that
#   - asks nothing (no question mark, no sentence phrased as a question or an instruction), AND
#   - explicitly talks about an earlier answer/response or about the interface, AND
#   - passes a judgement on it (wrong, not acceptable, should not, includes/exposes/repeats ...).
# Anything else - including "That answer is wrong. What is the correct total?" - goes to the ordinary path.
# ---------------------------------------------------------------------------------------------------------
# ALIS's own answer or its own interface - not "the contractor's response to RFI 12", "the result of the load
# calculation" or "the interface between the lighting system and the shades", which are about the documents.
_NOT_A_DOCUMENT_THING = r"(?!\s+(?:of|to|from|for|by|between|with|key|time|times|letter|form|plan|document)\b)"
_FEEDBACK_ABOUT = re.compile(
    r"\b(?:the|this|that|your|its|previous|prior|last|earlier|above|latest)\s+"
    r"(?:(?:previous|prior|last|earlier|above|latest|overall|whole|entire|source|first|second|final)\s+){0,2}"
    rf"(?:answer|response|reply)s?\b{_NOT_A_DOCUMENT_THING}"
    rf"|\b(?:the|this|your)\s+(?:interface|ui|screen|app|composer|sidebar)\b{_NOT_A_DOCUMENT_THING}", re.I)
_FEEDBACK_VERDICT = re.compile(
    r"\b(?:not\s+(?:acceptable|correct|right|accurate|helpful|useful|what\s+i\s+asked)|unacceptable|incorrect|wrong|"
    r"inaccurate|misleading|useless|confusing|broken|should\s+not|shouldn't|must\s+not|"
    r"includes?|included|exposes?|exposed|repeats?|repeated|leaks?|leaked|shows?|showed|displays?|displaying|"
    r"obstruct(?:s|ing|ed)?|is\s+correct|are\s+correct|was\s+correct)\b", re.I)
_ASKS_SOMETHING = re.compile(
    r"\?"
    r"|\b(?:what|which|who|where|when|why|how|please|can\s+you|could\s+you|would\s+you|will\s+you)\b"
    rf"|(?:^\W*|[,;:–—-]\s*|\b(?:then|and|also|kindly|you|to|me|now)\s+)(?:{_REQUEST_VERBS}|redo|retry|rerun|re-run|"
    r"regenerate|fix|correct|remove|answer|try|explain|describe|check|review|compare|use|add|include|exclude|rewrite|"
    r"revise|update|resend|repeat)\b", re.I)


def feedback_message(message: str) -> bool:
    """True when the message is feedback on an earlier answer or the interface and asks for nothing."""
    text = (message or "").strip()
    if not text or len(text) > 2000:
        return False
    sentences = [s.strip() for s in _SENTENCES.split(text) if s and s.strip()]
    if any(_ASKS_SOMETHING.search(s) for s in sentences):
        return False
    return bool(_FEEDBACK_ABOUT.search(text) and _FEEDBACK_VERDICT.search(text))
