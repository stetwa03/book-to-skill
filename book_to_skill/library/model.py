"""Shared vocabulary for the skill library: enums, ids, text normalisation.

Everything here is deterministic and stdlib-only. Semantic judgement (what a
competency is, whether two rules mean the same thing) is made by the agent and
arrives as a *proposal* JSON; this package validates, verifies and applies it.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from typing import Any, Iterable

SCHEMA_VERSION = 1

MODES = ("book", "chapter", "competency")
OPERATIONS = ("create", "evolve")

RELATION_TYPES = (
    "equivalent",
    "complementary",
    "extends",
    "alternative",
    "context-dependent",
    "conflicting",
    "supersedes",
    "unique",
)

ORIGINS = (
    "source-derived",
    "multi-source-synthesis",
    "ai-inference",
    "user-defined",
    "empirically-validated",
)

UNIT_TYPES = (
    "principle",
    "definition",
    "technique",
    "heuristic",
    "mental-model",
    "procedure-step",
    "decision-criterion",
    "constraint",
    "validation-method",
    "framework",
    "example",
    "anti-pattern",
)

UNIT_STATUSES = ("active", "superseded", "retired", "needs-review")

# Longest source fragment kept as a locator anchor. A locator, not a passage:
# generated skills must not carry raw book text.
MAX_ANCHOR_CHARS = 200

# Lexical similarity at or above which two statements are treated as probable
# restatements that the agent must classify explicitly.
NEAR_DUPLICATE_THRESHOLD = 0.8
# Similarity of competency descriptions that blocks creating a second skill.
DUPLICATE_SKILL_THRESHOLD = 0.6

_SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_STOPWORDS = frozenset(
    "a an and are as at be by for from in is it of on or that the this to with".split()
)


class LibraryError(ValueError):
    """One or more validation failures; `problems` lists every one of them."""

    def __init__(self, problems: Iterable[str] | str):
        if isinstance(problems, str):
            problems = [problems]
        self.problems = list(problems)
        super().__init__("; ".join(self.problems))


def normalize(text: str) -> str:
    """Fold case, compatibility forms, typographic quotes/dashes, whitespace."""
    text = unicodedata.normalize("NFKC", text)
    text = text.translate(
        {0x2018: "'", 0x2019: "'", 0x201C: '"', 0x201D: '"', 0x2013: "-", 0x2014: "-", 0xAD: None}
    )
    return re.sub(r"\s+", " ", text).strip().casefold()


def tokens(text: str) -> frozenset[str]:
    words = re.findall(r"[^\W_]+", normalize(text))
    return frozenset(w for w in words if len(w) > 2 and w not in _STOPWORDS)


def similarity(a: str, b: str) -> float:
    """Jaccard overlap of content words. A shortlist signal, never a verdict."""
    ta, tb = tokens(a), tokens(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def slugify(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def is_slug(text: Any) -> bool:
    return isinstance(text, str) and bool(_SLUG_RE.match(text)) and len(text) <= 64


def _digest(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()


def source_id(title: str, sha256: str) -> str:
    return f"src-{slugify(title)[:40].strip('-') or 'untitled'}-{sha256[:8]}"


def unit_id(source_ids: Iterable[str], origin: str, statement: str) -> str:
    """Stable id: the same statement from the same sources is the same unit."""
    return "ku-" + _digest(",".join(sorted(set(source_ids))), origin, normalize(statement))[:10]


def relationship_id(from_id: str, to_id: str | None, rel_type: str) -> str:
    return "rel-" + _digest(from_id, to_id or "", rel_type)[:10]


def text_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def as_list(value: Any) -> list:
    if value is None:
        return []
    return list(value) if isinstance(value, (list, tuple)) else [value]


def spec_item(item: Any) -> dict[str, Any]:
    """A spec line is either a string or {'text': ..., 'units': [...]}."""
    if isinstance(item, str):
        return {"text": item, "units": []}
    if isinstance(item, dict) and isinstance(item.get("text"), str):
        return {"text": item["text"], "units": [str(u) for u in as_list(item.get("units"))]}
    raise LibraryError(f"spec item must be a string or an object with 'text': {item!r}")
