"""Authoritative project / document / revision identity (foundation, off by default).

Architectural documents are revised. ALIS must be able to say WHICH project and WHICH revision an answer used,
and must not invent a "current" revision from filename order. This is a backwards-compatible data model plus a
resolver and authorization hooks — it does not migrate production collections and does not invent a
deployment's staff access policy.

Rules enforced:
- Stable identifiers for project, document, revision and a source content digest.
- Statuses: preliminary, issued, approved, superseded, unknown — never assumed from filename order.
- When identifiers or revision relationships are ambiguous, the ambiguity is PRESERVED (resolve returns an
  ``Ambiguous`` result), not silently resolved.
- Natural-language project-name matching resolves SCOPE, never authorization. Authorization is a separate,
  explicit entitlement check; with no entitlements defined, current authorized functionality is preserved
  (nothing newly restricted) and restrictive rollout stays gated on an owner decision.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


class DocumentStatus(str, Enum):
    preliminary = "preliminary"
    issued = "issued"
    approved = "approved"
    superseded = "superseded"
    unknown = "unknown"


@dataclass(frozen=True)
class DocumentIdentity:
    project_id: str
    document_id: str
    revision_id: str
    content_digest: str
    status: DocumentStatus = DocumentStatus.unknown
    supersedes: Optional[str] = None            # revision_id this one supersedes, if authoritatively known
    designated_current: bool = False            # set only by an explicit, authorized designation

    @property
    def key(self) -> str:
        return f"{self.project_id}/{self.document_id}@{self.revision_id}"


def content_digest(data: bytes | str) -> str:
    b = data.encode("utf-8") if isinstance(data, str) else data
    return hashlib.sha256(b).hexdigest()


@dataclass
class Resolution:
    """Result of resolving which revision to use."""
    chosen: Optional[DocumentIdentity]
    ambiguous: bool = False
    candidates: list = field(default_factory=list)
    reason: str = ""


def resolve_revision(candidates: list) -> Resolution:
    """Choose the revision to use among candidates for one (project, document).

    Order of authority: an explicitly designated-current revision wins. Otherwise, if exactly one is 'approved'
    and the rest are superseded/preliminary, that approved one wins. In every other case where currentness is
    not established — multiple approved, multiple designated, none designated/approved, or conflicting
    supersession — the ambiguity is PRESERVED (chosen=None, ambiguous=True). Filename / upload order is NEVER
    used to break the tie."""
    if not candidates:
        return Resolution(chosen=None, ambiguous=False, candidates=[], reason="no candidates")
    if len({c.document_id for c in candidates}) > 1 or len({c.project_id for c in candidates}) > 1:
        return Resolution(chosen=None, ambiguous=True, candidates=candidates,
                          reason="candidates span more than one project/document")
    designated = [c for c in candidates if c.designated_current]
    if len(designated) == 1:
        return Resolution(chosen=designated[0], candidates=candidates, reason="explicitly designated current")
    if len(designated) > 1:
        return Resolution(chosen=None, ambiguous=True, candidates=candidates, reason="multiple designated-current revisions")
    approved = [c for c in candidates if c.status == DocumentStatus.approved]
    if len(approved) == 1:
        # A lone approved revision is current ONLY when every other candidate is superseded or preliminary (safe
        # to ignore). If an 'issued'-for-construction or 'unknown'-status revision coexists, its currentness is
        # not established, so the honest result is ambiguous — otherwise an answer could be attributed to a stale
        # approved revision while a newer issued one is the real current drawing.
        others = [c for c in candidates if c.status != DocumentStatus.approved]
        if all(c.status in (DocumentStatus.superseded, DocumentStatus.preliminary) for c in others):
            return Resolution(chosen=approved[0], candidates=candidates,
                              reason="single approved revision (others superseded/preliminary)")
        return Resolution(chosen=None, ambiguous=True, candidates=candidates,
                          reason="one approved revision coexists with an issued/unknown revision — currentness not established")
    if len(approved) > 1:
        return Resolution(chosen=None, ambiguous=True, candidates=candidates, reason="multiple approved revisions — currentness not established")
    return Resolution(chosen=None, ambiguous=True, candidates=candidates,
                      reason="no designated or approved revision — currentness not established")


# ---------------------------------------------------------------------------
# Project scope + authorization. Scope (which project a question is about) is distinct from authorization
# (whether the asker may see it). NL matching resolves scope only.
# ---------------------------------------------------------------------------

def resolve_project_scope(query: str, known_projects: dict) -> Resolution:
    """Resolve the project a question is about to an EXPLICIT project id before retrieval. ``known_projects``
    maps project_id -> list of natural-language names/aliases. A unique case-insensitive name hit resolves the
    scope; zero or multiple hits are ambiguous (the caller must disambiguate, not guess)."""
    q = (query or "").lower()
    hits = [pid for pid, names in known_projects.items() if any(n.lower() in q for n in names)]
    if len(hits) == 1:
        return Resolution(chosen=hits[0], candidates=hits, reason="unique project name match")
    if not hits:
        return Resolution(chosen=None, ambiguous=False, candidates=[], reason="no project named")
    return Resolution(chosen=None, ambiguous=True, candidates=hits, reason="query names more than one project")


@dataclass
class AuthorizationDecision:
    allowed: bool
    enforced: bool                               # False => policy not defined; current functionality preserved
    reason: str


def authorize(project_id: str, user_entitlements: Optional[dict]) -> AuthorizationDecision:
    """Authorization hook. ``user_entitlements`` maps user/role -> set of allowed project_ids, OR is None/empty
    when no entitlement policy has been defined. With no policy, access is PRESERVED (allowed, not enforced) and
    restrictive rollout stays an owner decision — we never invent an access policy. NL name matching is never
    treated as proof of authorization: this check is by explicit project id against the entitlement set."""
    if not user_entitlements:
        return AuthorizationDecision(allowed=True, enforced=False, reason="no entitlement policy defined — access preserved (owner-gated rollout)")
    allowed_ids = set()
    for ids in user_entitlements.values():
        allowed_ids |= set(ids)
    ok = project_id in allowed_ids
    return AuthorizationDecision(allowed=ok, enforced=True,
                                 reason="authorized by entitlements" if ok else "not in the authorized project set")
