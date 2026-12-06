"""Multi-source skill library: create and evolve book, chapter and competency skills.

Deterministic, stdlib-only. The agent supplies semantic judgement as a proposal
JSON (see references/library-and-evolve.md); this package verifies and applies it.
"""

from .integrate import apply_plan, build_plan, candidates, explain, remove_source
from .model import LibraryError

__all__ = ["LibraryError", "apply_plan", "build_plan", "candidates", "explain", "remove_source"]
