"""Check an answer against the evidence returned by tools.

Rules (all deterministic, no LLM):
 1. Every [ID] cited in the answer must have been returned by a tool in this run.
 2. Every sentence that mentions a constraint must cite a record of the matching kind:
      conservation area -> CA: (or DS:conservation-area@ for "none found")
      article 4         -> A4: (or DS:article-4-direction-area@)
      listed            -> NHLE: (or DS:listed-building@)
      flood zone        -> FZ: (or DS:flood-zone@)
 3. Optional: a sentence asserting a constraint applies may not cite only the DS: "none found" record.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

CITE_RE = re.compile(r"\[([A-Z0-9]+:[^\]\s,;]+)\]")
# Simple sentence split, tolerant of ids containing dots.
SENT_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z(*\-])|\n+")

CONSTRAINTS = {
    "conservation_area": (re.compile(r"conservation area", re.I), ("CA:", "DS:conservation-area@")),
    "article_4": (re.compile(r"article\s*4", re.I), ("A4:", "DS:article-4-direction-area@")),
    "listed_building": (re.compile(r"\blisted\b|listed building consent", re.I), ("NHLE:", "DS:listed-building@")),
    "flood_zone": (re.compile(r"flood\s*zone|flood risk", re.I), ("FZ:", "DS:flood-zone@")),
}


@dataclass
class Issue:
    kind: str          # unknown_citation | uncited_constraint
    sentence: str
    detail: str


def check(answer: str, known_ids: set[str]) -> list[Issue]:
    issues: list[Issue] = []
    for cid in CITE_RE.findall(answer):
        if cid not in known_ids:
            issues.append(Issue("unknown_citation", cid, "cited id was not returned by any tool"))
    for sent in filter(None, (s.strip() for s in SENT_RE.split(answer))):
        cites = CITE_RE.findall(sent)
        for name, (pat, prefixes) in CONSTRAINTS.items():
            if pat.search(sent) and not any(c.startswith(prefixes) for c in cites):
                issues.append(Issue("uncited_constraint", sent,
                                    f"mentions {name} without a {' / '.join(prefixes)} citation"))
    return issues


def missing_constraint_kinds(text: str, ids: list[str]) -> list[str]:
    """Constraint kinds mentioned in text (as a whole) with no id of the matching kind in ids."""
    return [name for name, (pat, prefixes) in CONSTRAINTS.items()
            if pat.search(text) and not any(i.startswith(prefixes) for i in ids)]


def known_ids_from(tool_outputs: list[dict]) -> set[str]:
    ids: set[str] = set()
    for o in tool_outputs:
        ids.update(o.get("citations", {}).keys())
    return ids


def near_boundary_ids(tool_outputs: list[dict]) -> set[str]:
    """Record ids the tools reported as near_boundary (the home is within NEAR_BOUNDARY_M of the edge)."""
    ids: set[str] = set()
    for o in tool_outputs:
        ids |= _near_ids_of(o)
    return ids


def near_boundary_ids_by_home(tool_outputs: list[dict]) -> dict[str, set[str]]:
    """The same, per home: {uprn: ids} for each tool output about one home (exactly one UPRN: citation).
    Used for street answers, where each claim is about one home: a home on a zone edge must not make
    the same zone id a boundary case for its neighbours."""
    by_home: dict[str, set[str]] = {}
    for o in tool_outputs:
        res = o.get("result")
        if isinstance(res, dict) and isinstance(res.get("on_boundary"), list):   # homes_with_constraint
            for e in res["on_boundary"]:
                by_home.setdefault(str(e["uprn"]), set()).update(e["check_ids"])
            continue
        uprns = [c.split(":", 1)[1] for c in o.get("citations", {}) if c.startswith("UPRN:")]
        if len(uprns) == 1:
            by_home.setdefault(uprns[0], set()).update(_near_ids_of(o))
    return by_home


def _near_ids_of(o: dict) -> set[str]:
    ids: set[str] = set()
    res = o.get("result")
    if not isinstance(res, dict):
        return ids
    for e in res.get("on_boundary") or []:   # homes_with_constraint: one entry per home on an edge
        ids.update(e["check_ids"])
    for v in res.values():
        if isinstance(v, dict) and v.get("near_boundary"):   # beside any status
            ids.update(r["id"] for r in v["near_boundary"])
            ids.update([v["checked"]] if v.get("checked") else [])   # "none found" is not clean either
            if "edges" in v:   # flood: the zone ids at the point too, so no flood claim is a clean in/out
                ids.update(r["id"] for r in v.get("records", []))
    return ids
