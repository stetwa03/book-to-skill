"""On-disk skill state: managed blocks, version snapshots, rollback, registry.

Nothing is overwritten for good. Every write is followed by a full snapshot
under `knowledge/history/v<N>/`; rollback restores a snapshot as a *new*
version. Text a user wrote outside the managed blocks is never touched, and a
managed block the user edited is kept (the fresh render goes to
`knowledge/proposed/`).
"""

from __future__ import annotations

import copy
import json
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any

from .model import DUPLICATE_SKILL_THRESHOLD, SCHEMA_VERSION, LibraryError, similarity, text_sha256
from .render import render_changelog_entry, render_skill
from .sources import today

REGISTRY_FILE = "library.json"
_FRONTMATTER = "__frontmatter__"
_BLOCK_RE = re.compile(r"<!-- b2s:begin (?P<name>\S+) -->\n(?P<body>.*?)\n<!-- b2s:end (?P=name) -->\n?", re.S)


def _hash(text: str) -> str:
    return text_sha256(text.strip())


def _block(name: str, body: str) -> str:
    return f"<!-- b2s:begin {name} -->\n{body.strip()}\n<!-- b2s:end {name} -->\n"


def _swap_block(body: str, name: str, replacement: str) -> str:
    pattern = re.compile(rf"<!-- b2s:begin {re.escape(name)} -->\n.*?\n<!-- b2s:end {re.escape(name)} -->\n?", re.S)
    return pattern.sub(lambda _m: replacement, body, count=1)


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".b2s-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def write_json(path: Path, payload: Any) -> None:
    write_text(path, json.dumps(payload, indent=2, ensure_ascii=False) + "\n")


def read_json(path: Path, default: Any = None) -> Any:
    if not path.is_file():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def _split_frontmatter(text: str) -> tuple[str | None, str]:
    if text.startswith("---\n"):
        end = text.find("\n---\n", 4)
        if end >= 0:
            return text[: end + 4], text[end + 5 :]
    return None, text


def merge_managed(
    existing: str | None,
    frontmatter: str | None,
    blocks: list,
    recorded: dict[str, str],
    overwrite: bool = False,
) -> tuple[str | None, dict[str, str], list[tuple[str, str]]]:
    """Merge a fresh render into an existing file.

    Returns (new text or None to delete, new block hashes, kept manual edits as
    (block name, fresh render that was not applied)).
    """
    kept: list[tuple[str, str]] = []
    hashes: dict[str, str] = {}
    old_front, body = _split_frontmatter(existing or "")
    current = {m.group("name"): m.group("body") for m in _BLOCK_RE.finditer(body)}

    def user_changed(name: str, text: str | None) -> bool:
        return not overwrite and name in recorded and (text is None or _hash(text) != recorded[name])

    front = frontmatter
    if frontmatter is not None and existing is not None and user_changed(_FRONTMATTER, old_front):
        front = old_front
        hashes[_FRONTMATTER] = recorded[_FRONTMATTER]
        kept.append(("frontmatter", frontmatter))
    elif frontmatter is not None:
        hashes[_FRONTMATTER] = _hash(frontmatter)
    elif old_front is not None:
        front = old_front

    wanted = dict(blocks)
    for name, text in current.items():
        if name in wanted:
            continue
        if name in recorded and _hash(text) == recorded[name]:
            body = _swap_block(body, name, "")  # stale and untouched: drop
    additions = []
    for name, text in blocks:
        if name in current:
            if user_changed(name, current[name]):
                hashes[name] = recorded[name]
                kept.append((name, text))
                continue
            body = _swap_block(body, name, _block(name, text))
        elif existing is not None and user_changed(name, None):
            hashes[name] = recorded[name]
            kept.append((f"{name} (block deleted by user)", text))
            continue
        else:
            additions.append(_block(name, text))
        hashes[name] = _hash(text)

    body = re.sub(r"\n{3,}", "\n\n", body.strip("\n"))
    if additions:
        body = (body + "\n\n" if body else "") + "\n".join(additions)
    if not blocks and not body.strip():
        return None, {}, kept
    text = (front + "\n\n" if front else "") + body.rstrip("\n") + "\n"
    return text, hashes, kept


# --- skill state -----------------------------------------------------------


def knowledge_dir(skill_dir: Path) -> Path:
    return skill_dir / "knowledge"


def history_dir(skill_dir: Path) -> Path:
    return knowledge_dir(skill_dir) / "history"


def is_skill(skill_dir: Path) -> bool:
    return (knowledge_dir(skill_dir) / "skill.json").is_file()


def load_skill(skill_dir: Path) -> dict[str, Any]:
    kdir = knowledge_dir(skill_dir)
    meta = read_json(kdir / "skill.json")
    if meta is None:
        raise LibraryError(f"{skill_dir} is not a library skill (no knowledge/skill.json)")
    return {
        "meta": meta,
        "sources": {s["id"]: s for s in read_json(kdir / "sources.json", {"sources": []})["sources"]},
        "units": {u["id"]: u for u in read_json(kdir / "knowledge-units.json", {"units": []})["units"]},
        "relationships": read_json(kdir / "relationships.json", {"relationships": []})["relationships"],
    }


def _tree_hashes(root: Path) -> dict[str, str]:
    out = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if path.is_file() and rel != "evolution-report.json" and not rel.startswith(("knowledge/history/", "knowledge/proposed/")):
            out[rel] = text_sha256(path.read_text(encoding="utf-8", errors="replace"))
    return out


def _copy_tree(src: Path, dst: Path) -> None:
    def ignore(directory: str, names: list[str]) -> list[str]:
        return [n for n in names if Path(directory) == knowledge_dir(src) and n in ("history", "proposed")]

    shutil.copytree(src, dst, ignore=ignore)


def versions(skill_dir: Path) -> list[int]:
    hdir = history_dir(skill_dir)
    if not hdir.is_dir():
        return []
    return sorted(int(p.name[1:]) for p in hdir.iterdir() if re.fullmatch(r"v\d+", p.name))


def protect_manual_state(skill_dir: Path) -> str | None:
    """Snapshot the working tree if it differs from the last version snapshot."""
    known = versions(skill_dir)
    if not known:
        return None
    last = history_dir(skill_dir) / f"v{known[-1]}"
    if _tree_hashes(skill_dir) == _tree_hashes(last):
        return None
    index = 1
    while (history_dir(skill_dir) / f"v{known[-1]}-manual-{index}").exists():
        index += 1
    target = history_dir(skill_dir) / f"v{known[-1]}-manual-{index}"
    _copy_tree(skill_dir, target)
    return target.name


def save_skill(skill_dir: Path, state: dict[str, Any], report: dict[str, Any], overwrite_manual: bool = False) -> None:
    """Write knowledge files, re-render managed blocks, snapshot the version.

    `report` gains `manual_edits_preserved` and is stored with the snapshot.
    """
    kdir = knowledge_dir(skill_dir)
    skill_dir.mkdir(parents=True, exist_ok=True)
    protect_manual_state(skill_dir)
    manifest = read_json(kdir / "manifest.json", {"files": {}})["files"]
    version = state["meta"]["version"]

    rendered = render_skill(state)
    preserved: list[str] = []
    new_manifest: dict[str, dict[str, str]] = {}

    def apply(rel: str, frontmatter: str | None, blocks: list) -> None:
        path = skill_dir / rel
        existing = path.read_text(encoding="utf-8") if path.is_file() else None
        text, hashes, kept = merge_managed(existing, frontmatter, blocks, manifest.get(rel, {}), overwrite_manual)
        for name, fresh in kept:
            preserved.append(f"{rel} [{name}]")
            write_text(kdir / "proposed" / f"v{version}" / f"{rel.replace('/', '__')}__{name.split()[0]}.md", fresh.strip() + "\n")
        if text is None:
            path.unlink(missing_ok=True)
        else:
            write_text(path, text)
            new_manifest[rel] = hashes

    for rel, spec in rendered.items():
        apply(rel, spec["frontmatter"], spec["blocks"])
    for rel in manifest:
        if rel not in rendered and rel != "CHANGELOG.md":
            apply(rel, None, [])

    report["manual_edits_preserved"] = preserved
    state["meta"].setdefault("changelog", []).append({"version": version, "text": render_changelog_entry(report)})
    apply("CHANGELOG.md", None, [("title", "# Changelog")] + [(f"v{e['version']}", e["text"]) for e in state["meta"]["changelog"]])

    write_json(kdir / "skill.json", state["meta"])
    write_json(kdir / "sources.json", {"schema_version": SCHEMA_VERSION, "sources": sorted(state["sources"].values(), key=lambda s: s["id"])})
    write_json(kdir / "knowledge-units.json", {"schema_version": SCHEMA_VERSION, "units": list(state["units"].values())})
    if state["relationships"]:
        write_json(kdir / "relationships.json", {"schema_version": SCHEMA_VERSION, "relationships": state["relationships"]})
    else:
        (kdir / "relationships.json").unlink(missing_ok=True)
    write_json(kdir / "manifest.json", {"files": new_manifest})

    snapshot = history_dir(skill_dir) / f"v{version}"
    if snapshot.exists():
        raise LibraryError(f"version v{version} of {skill_dir.name} already exists; refusing to overwrite history")
    _copy_tree(skill_dir, snapshot)
    write_json(snapshot / "evolution-report.json", report)


# --- comparison ------------------------------------------------------------


def _live(unit: dict[str, Any]) -> bool:
    return unit["status"] in ("active", "needs-review")


def _unresolved(state: dict[str, Any]) -> set[str]:
    return {r["id"] for r in state["relationships"] if r["type"] == "conflicting" and r["status"] == "active" and r["resolution"]["status"] == "unresolved"}


def diff_states(before: dict[str, Any] | None, after: dict[str, Any]) -> dict[str, Any]:
    before = before or {"units": {}, "sources": {}, "relationships": []}
    out: dict[str, Any] = {k: [] for k in ("units_added", "units_changed", "units_withdrawn", "units_needing_review")}
    for uid, unit in after["units"].items():
        old = before["units"].get(uid)
        entry = {"id": uid, "summary": unit["statement"].strip()}
        if old is None:
            if _live(unit):
                out["units_added"].append(entry)
            continue
        if _live(old) and not _live(unit):
            out["units_withdrawn"].append({"id": uid, "summary": f"{unit['status']}: {unit['statement'].strip()}"})
            continue
        if unit["status"] == "needs-review" and old["status"] != "needs-review":
            out["units_needing_review"].append(entry)
        changes = []
        if old["statement"] != unit["statement"]:
            changes.append("statement revised")
        old_src = {r["source"] for r in old.get("sources", [])}
        new_src = {r["source"] for r in unit.get("sources", [])}
        if new_src - old_src:
            changes.append("sources added: " + ", ".join(sorted(new_src - old_src)))
        if old_src - new_src:
            changes.append("sources removed: " + ", ".join(sorted(old_src - new_src)))
        if old["status"] != unit["status"]:
            changes.append(f"status {old['status']} -> {unit['status']}")
        if changes and _live(unit):
            out["units_changed"].append({"id": uid, "summary": "; ".join(changes)})
    out["sources_added"] = [after["sources"][s]["title"] for s in sorted(set(after["sources"]) - set(before["sources"]))]
    out["sources_removed"] = [before["sources"][s]["title"] for s in sorted(set(before["sources"]) - set(after["sources"]))]
    old_rel = {r["id"]: r for r in before["relationships"]}
    out["relationships_added"] = [f"{r['from']} {r['type']} {r.get('to') or '-'}" for r in after["relationships"] if r["id"] not in old_rel and r["type"] != "unique"]
    out["conflicts_unresolved"] = sorted(_unresolved(after))
    out["conflicts_resolved"] = sorted(
        r["id"] for r in after["relationships"]
        if r["type"] == "conflicting" and r["resolution"]["status"] == "resolved"
        and (r["id"] not in old_rel or old_rel[r["id"]]["resolution"]["status"] != "resolved")
    )
    return out


def load_version(skill_dir: Path, version: int) -> dict[str, Any]:
    snapshot = history_dir(skill_dir) / f"v{version}"
    if not snapshot.is_dir():
        raise LibraryError(f"{skill_dir.name} has no version v{version} (known: {versions(skill_dir)})")
    return load_skill(snapshot)


def rollback(skill_dir: Path, to_version: int) -> dict[str, Any]:
    """Restore snapshot `to_version` as a new version. History is kept."""
    current = load_skill(skill_dir)
    target = load_version(skill_dir, to_version)
    protect_manual_state(skill_dir)
    snapshot = history_dir(skill_dir) / f"v{to_version}"
    for child in skill_dir.iterdir():
        if child.name == "knowledge":
            for inner in child.iterdir():
                if inner.name not in ("history", "proposed"):
                    inner.unlink() if inner.is_file() else shutil.rmtree(inner)
        elif child.is_dir():
            shutil.rmtree(child)
        else:
            child.unlink()
    shutil.copytree(snapshot, skill_dir, dirs_exist_ok=True)
    (skill_dir / "evolution-report.json").unlink(missing_ok=True)

    state = copy.deepcopy(target)
    state["meta"]["version"] = current["meta"]["version"] + 1
    state["meta"]["updated_on"] = today()
    state["meta"]["changelog"] = current["meta"].get("changelog", [])
    report = {
        "skill": skill_dir.name, "version": state["meta"]["version"], "date": today(),
        "operation": f"rollback to v{to_version}", **diff_states(current, state),
        "decisions": [f"Restored the state of v{to_version}; versions up to v{current['meta']['version']} stay in knowledge/history."],
    }
    save_skill(skill_dir, state, report)
    return report


# --- library registry ------------------------------------------------------


def load_library(library: Path) -> dict[str, dict[str, Any]]:
    if not library.is_dir():
        return {}
    return {p.name: load_skill(p) for p in sorted(library.iterdir()) if p.is_dir() and is_skill(p)}


def skill_signature(meta: dict[str, Any]) -> str:
    return f"{meta['slug'].replace('-', ' ')} {meta['title']} {meta['competency']}"


def rebuild_registry(library: Path) -> dict[str, Any]:
    skills = load_library(library)
    sources: dict[str, Any] = {}
    owners: dict[str, list[str]] = {}
    entries = {}
    for slug, state in skills.items():
        meta = state["meta"]
        depends = sorted({r["to_skill"] for r in state["relationships"] if r.get("to_skill")} | set(meta.get("depends_on", [])))
        entries[slug] = {
            "title": meta["title"], "competency": meta["competency"], "description": meta["description"],
            "mode": meta["mode"], "scope": meta.get("scope"), "version": meta["version"],
            "updated_on": meta["updated_on"], "sources": sorted(state["sources"]),
            "active_units": sum(1 for u in state["units"].values() if _live(u)),
            "unresolved_conflicts": len(_unresolved(state)), "depends_on": depends,
        }
        for sid, src in state["sources"].items():
            sources.setdefault(sid, {**src, "skills": []})["skills"].append(slug)
        for uid, unit in state["units"].items():
            if _live(unit):
                owners.setdefault(uid, []).append(slug)
    duplicates = []
    slugs = sorted(skills)
    for i, a in enumerate(slugs):
        for b in slugs[i + 1 :]:
            score = similarity(skill_signature(skills[a]["meta"]), skill_signature(skills[b]["meta"]))
            ua = {u for u, s in owners.items() if a in s}
            ub = {u for u, s in owners.items() if b in s}
            overlap = len(ua & ub) / min(len(ua), len(ub)) if ua and ub else 0.0
            if score >= DUPLICATE_SKILL_THRESHOLD or overlap >= 0.5:
                duplicates.append({"skills": [a, b], "scope_similarity": round(score, 2), "shared_unit_ratio": round(overlap, 2)})
    registry = {
        "schema_version": SCHEMA_VERSION, "updated_on": today(), "skills": entries, "sources": sources,
        "shared_units": {u: s for u, s in sorted(owners.items()) if len(s) > 1},
        "potential_duplicates": duplicates,
    }
    write_json(library / REGISTRY_FILE, registry)
    return registry
