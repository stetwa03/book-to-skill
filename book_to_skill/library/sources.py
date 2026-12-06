"""Source registry records and locator verification.

A locator is accepted only if it can be checked against the extracted text:
the quoted anchor must occur in the source, chapter labels are derived from the
extractor's `chapter_ranges`, and page numbers are accepted only when the
opt-in `pdf_pages.json` sidecar shows the anchor on that page. Anything that
cannot be checked is recorded as `locator_status: "unavailable"` — never
invented.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .model import MAX_ANCHOR_CHARS, as_list, normalize, source_id, text_sha256


def today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


@dataclass
class SourceText:
    """Extracted text of one source plus whatever structure evidence exists."""

    lines: list[str] = field(default_factory=list)
    chapter_ranges: list[dict[str, Any]] = field(default_factory=list)
    pages: dict[int, str] = field(default_factory=dict)  # physical page -> normalised text
    _norm: str = ""
    _line_at: list[int] = field(default_factory=list)  # char offset -> 1-based line

    def index(self) -> None:
        parts: list[str] = []
        line_at: list[int] = []
        for number, line in enumerate(self.lines, start=1):
            norm = normalize(line)
            if not norm:
                continue
            chunk = norm + " "
            parts.append(chunk)
            line_at.extend([number] * len(chunk))
        self._norm = "".join(parts)
        self._line_at = line_at

    def find(self, quote: str) -> tuple[int, int] | None:
        """1-based inclusive line span of the first occurrence, or None."""
        needle = normalize(quote)
        if not needle:
            return None
        at = self._norm.find(needle)
        if at < 0:
            return None
        return self._line_at[at], self._line_at[at + len(needle) - 1]

    def chapter_at(self, line: int) -> str | None:
        for entry in self.chapter_ranges:
            if entry.get("start_line", 0) <= line <= entry.get("end_line", -1):
                return str(entry.get("title", "")).lstrip("# ").strip() or None
        return None

    def pages_with(self, quote: str) -> list[int]:
        needle = normalize(quote)
        return sorted(page for page, text in self.pages.items() if needle in text)


def _resolve(base: Path, value: str) -> Path:
    path = Path(value).expanduser()
    return path if path.is_absolute() else base / path


def prepare_source(entry: dict[str, Any], base: Path) -> tuple[dict[str, Any], SourceText]:
    """Build the registry record and text evidence for one proposal source.

    Raises ValueError with a precise message on unusable input.
    """
    title = entry.get("title")
    if not isinstance(title, str) or not title.strip():
        raise ValueError("source needs a non-empty 'title'")
    src_type = entry.get("type")
    if not isinstance(src_type, str) or not src_type.strip():
        raise ValueError(f"source {title!r} needs a 'type' (book, paper, documentation, ...)")

    evidence = SourceText()
    metadata: dict[str, Any] = {}
    if entry.get("metadata_path"):
        metadata = json.loads(_resolve(base, entry["metadata_path"]).read_text(encoding="utf-8"))
        evidence.chapter_ranges = [r for r in as_list(metadata.get("chapter_ranges")) if isinstance(r, dict)]

    text_path = _resolve(base, entry["text_path"]) if entry.get("text_path") else None
    file_path = _resolve(base, entry["path"]) if entry.get("path") else None
    if text_path is None and file_path is not None and file_path.suffix.lower() in {".md", ".txt", ".markdown"}:
        text_path = file_path
    if text_path is not None:
        evidence.lines = text_path.read_text(encoding="utf-8").splitlines()
    elif isinstance(entry.get("text"), str):
        # Inline material: expert notes, user instructions, test results.
        evidence.lines = entry["text"].splitlines()
    evidence.index()

    if entry.get("pages_path"):
        sidecar = json.loads(_resolve(base, entry["pages_path"]).read_text(encoding="utf-8"))
        for src in as_list(sidecar.get("sources")):
            if src.get("status") != "ok":
                continue
            for record in as_list(src.get("pages")):
                if isinstance(record.get("physical_page"), int):
                    evidence.pages[record["physical_page"]] = normalize(str(record.get("text", "")))

    recorded = [s for s in as_list(metadata.get("sources")) if isinstance(s, dict)]
    if file_path is not None and file_path.is_file():
        sha256 = sha256_file(file_path)
    elif len(recorded) == 1 and isinstance(recorded[0].get("sha256"), str):
        sha256 = recorded[0]["sha256"]
    elif evidence.lines:
        sha256 = text_sha256("\n".join(evidence.lines))
    else:
        raise ValueError(f"source {title!r} has no readable file or text to fingerprint")

    identifiers = {k: str(v) for k, v in (entry.get("identifiers") or {}).items() if v}
    record = {
        "id": source_id(title, sha256),
        "title": title.strip(),
        "authors": [str(a) for a in as_list(entry.get("authors"))],
        "year": entry.get("year"),
        "edition": entry.get("edition"),
        "identifiers": identifiers,
        "type": src_type.strip(),
        "location": str(entry.get("path") or entry.get("text_path") or "inline"),
        "sha256": sha256,
        "added_on": today(),
    }
    return record, evidence


def verify_reference(ref: dict[str, Any], src_id: str, evidence: SourceText | None) -> dict[str, Any]:
    """Return the stored form of one source reference, or raise ValueError."""
    quote = ref.get("quote")
    pages = [p for p in as_list(ref.get("pages")) if p is not None]
    out: dict[str, Any] = {
        "source": src_id,
        "chapter": ref.get("chapter"),
        "section": ref.get("section"),
        "pages": None,
        "lines": None,
        "anchor": None,
        "locator_status": "unavailable",
    }
    if not quote:
        if pages:
            raise ValueError(f"{src_id}: page numbers given without a quote that can verify them")
        return out
    if not isinstance(quote, str) or len(quote) > MAX_ANCHOR_CHARS:
        raise ValueError(f"{src_id}: 'quote' must be a locator anchor of at most {MAX_ANCHOR_CHARS} characters")
    if evidence is None or not evidence.lines:
        raise ValueError(f"{src_id}: a quote was given but the source text is not available to verify it")
    span = evidence.find(quote)
    if span is None:
        raise ValueError(f"{src_id}: quote not found in source text: {quote[:60]!r}")
    out.update(lines=[span[0], span[1]], anchor=quote.strip(), locator_status="verified")

    derived = evidence.chapter_at(span[0])
    if derived:
        claimed = ref.get("chapter")
        if claimed and normalize(str(claimed)) not in normalize(derived) and normalize(derived) not in normalize(str(claimed)):
            raise ValueError(f"{src_id}: quote is in chapter {derived!r}, not the declared {claimed!r}")
        out["chapter"] = derived

    if evidence.pages:
        found = evidence.pages_with(quote)
        if pages:
            if not set(pages) & set(found):
                raise ValueError(f"{src_id}: quote is not on declared page(s) {pages}; page evidence shows {found or 'none'}")
            out["pages"] = sorted(set(pages) & set(found))
        elif found:
            out["pages"] = found
    elif pages:
        raise ValueError(f"{src_id}: page numbers given but no page evidence (pdf_pages.json) was supplied")
    return out
