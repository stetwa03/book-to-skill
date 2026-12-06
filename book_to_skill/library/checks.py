"""Structural validation of library skills, and the optional coordinator skill."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .model import ORIGINS, RELATION_TYPES, UNIT_STATUSES, UNIT_TYPES, LibraryError, is_slug
from .store import load_library, merge_managed, read_json, rebuild_registry, write_json, write_text

# SKILL.md is always-loaded context; references are not. Keep the entry small.
SKILL_MD_MAX_LINES = 200
_REF_LINK = re.compile(r"`(references/[a-z0-9-]+\.md)`")


def validate_skill(skill_dir: Path, state: dict[str, Any], library: dict[str, Any]) -> list[str]:
    problems: list[str] = []
    slug, meta = skill_dir.name, state["meta"]
    if meta["slug"] != slug or not is_slug(slug):
        problems.append(f"directory name '{slug}' does not match skill slug '{meta['slug']}'")

    ids = set(state["units"])
    for uid, unit in state["units"].items():
        where = f"unit {uid}"
        if unit["type"] not in UNIT_TYPES or unit["origin"] not in ORIGINS or unit["status"] not in UNIT_STATUSES:
            problems.append(f"{where}: invalid type, origin or status")
        live = unit["status"] in ("active", "needs-review")
        if live and unit["origin"] == "source-derived" and not unit.get("sources"):
            problems.append(f"{where}: source-derived but cites no source")
        for ref in unit.get("sources", []):
            if ref["source"] not in state["sources"]:
                problems.append(f"{where}: cites unregistered source {ref['source']}")
            verified = ref.get("locator_status") == "verified"
            if verified and not (ref.get("anchor") and ref.get("lines")):
                problems.append(f"{where}: locator marked verified without anchor and line span")
            if ref.get("pages") and not verified:
                problems.append(f"{where}: page numbers on an unverified locator")
        for parent in unit.get("derived_from") or []:
            if parent not in ids and not any(parent in st["units"] for st in library.values()):
                problems.append(f"{where}: derived from unknown unit {parent}")
        if not unit.get("history"):
            problems.append(f"{where}: has no history")

    for rel in state["relationships"]:
        if rel["type"] not in RELATION_TYPES:
            problems.append(f"relationship {rel['id']}: invalid type")
        if rel["from"] not in ids:
            problems.append(f"relationship {rel['id']}: 'from' unit missing")
        if rel.get("to") and rel["to"] not in ids:
            other = library.get(rel.get("to_skill") or "")
            if other is None or rel["to"] not in other["units"]:
                problems.append(f"relationship {rel['id']}: 'to' unit {rel['to']} not found")

    for field, items in meta["spec"].items():
        for item in items:
            for uid in item["units"] if isinstance(item, dict) else []:
                if uid not in ids or state["units"][uid]["status"] not in ("active", "needs-review"):
                    problems.append(f"{field}: instruction cites unusable unit {uid}")

    skill_md = skill_dir / "SKILL.md"
    if not skill_md.is_file():
        return problems + ["SKILL.md is missing"]
    text = skill_md.read_text(encoding="utf-8")
    front = re.match(r"---\n(.*?)\n---\n", text, re.S)
    if not front or not re.search(rf"^name: {re.escape(slug)}$", front.group(1), re.M):
        problems.append("SKILL.md frontmatter 'name' must equal the directory name")
    if not front or not re.search(r"^description: .{1,1100}$", front.group(1), re.M):
        problems.append("SKILL.md frontmatter needs a one-line 'description'")
    if len(text.splitlines()) > SKILL_MD_MAX_LINES:
        problems.append(f"SKILL.md has more than {SKILL_MD_MAX_LINES} lines; move knowledge into references/")
    if re.search(r"\b[0-9a-f]{64}\b|\bsrc-[a-z0-9-]+-[0-9a-f]{8}\b", text):
        problems.append("SKILL.md carries source metadata; it belongs in knowledge/ and references/source-index.md")
    linked = set(_REF_LINK.findall(text))
    present = {p.relative_to(skill_dir).as_posix() for p in (skill_dir / "references").glob("*.md")} if (skill_dir / "references").is_dir() else set()
    for path in sorted(linked - present):
        problems.append(f"SKILL.md points to missing {path}")
    for path in sorted(present - linked):
        problems.append(f"{path} is not reachable from SKILL.md")
    for path in sorted(present):
        if not (skill_dir / path).read_text(encoding="utf-8").strip():
            problems.append(f"{path} is empty")
    return problems


def validate_library(library: Path, skill: str | None = None) -> dict[str, list[str]]:
    states = load_library(library)
    if skill is not None and skill not in states:
        raise LibraryError(f"no skill '{skill}' in {library}")
    return {slug: validate_skill(library / slug, state, states) for slug, state in states.items() if skill in (None, slug)}


def write_coordinator(library: Path, name: str) -> Path:
    """Write a routing skill that sends the agent to the right competency."""
    if not is_slug(name):
        raise LibraryError("coordinator name must be a lowercase-hyphenated slug")
    registry = rebuild_registry(library)
    if name in registry["skills"]:
        raise LibraryError(f"'{name}' is a knowledge skill in this library; choose another coordinator name")
    states = load_library(library)
    rows = []
    for slug, entry in sorted(registry["skills"].items()):
        triggers = [i["text"] if isinstance(i, dict) else i for i in states[slug]["meta"]["spec"].get("activation", [])][:2]
        needs = f" Needs: {', '.join(entry['depends_on'])}." if entry["depends_on"] else ""
        rows.append(f"- **`{slug}`** — {entry['competency']}. Use when: {'; '.join(triggers)}.{needs}")
    blocks = [
        ("overview", f"# {name}\n\nRoutes work to the competency skills of this library. It holds no knowledge itself."),
        ("routing", "## Which skill to load\n\nLoad one skill at a time; load the next only when the task moves on.\n\n" + "\n".join(rows)),
    ]
    description = "Routes a task to the right competency skill in this library: " + ", ".join(sorted(registry["skills"]))
    frontmatter = f'---\nname: {name}\ndescription: "{description[:1000]}"\n---'
    target = library / name
    record = target / "coordinator.json"
    existing = (target / "SKILL.md").read_text(encoding="utf-8") if (target / "SKILL.md").is_file() else None
    text, hashes, _kept = merge_managed(existing, frontmatter, blocks, read_json(record, {}))
    write_text(target / "SKILL.md", text or "")
    write_json(record, hashes)
    return target / "SKILL.md"
