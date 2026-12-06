"""Turn an agent proposal into a reviewable plan, then apply it.

One code path serves all six mode x operation combinations: `book`, `chapter`
and `competency` only differ in how many skills a proposal may hold and how a
skill's scope is checked; `create` and `evolve` only differ in whether the
target skills exist. Relationship semantics (what `equivalent`, `conflicting`,
`supersedes` ... do to stored knowledge) are applied here, deterministically.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from .model import (
    DUPLICATE_SKILL_THRESHOLD, MODES, NEAR_DUPLICATE_THRESHOLD, OPERATIONS, ORIGINS, RELATION_TYPES,
    UNIT_TYPES, LibraryError, as_list, is_slug, normalize, relationship_id, similarity, spec_item,
    text_sha256, unit_id,
)
from .sources import prepare_source, today, verify_reference
from .store import diff_states, load_library, load_skill, rebuild_registry, save_skill, skill_signature

SPEC_KEYS = (
    "activation", "not_for", "inputs", "questions", "procedure", "decision_rules",
    "variants", "outputs", "validation", "pitfalls", "related_skills",
)
REQUIRED_SPEC = ("activation", "not_for", "inputs", "procedure", "outputs", "validation", "pitfalls")


def _live(unit: dict[str, Any]) -> bool:
    return unit["status"] in ("active", "needs-review")


def _event(unit: dict[str, Any], version: int, event: str, **detail: Any) -> None:
    unit.setdefault("history", []).append({"version": version, "date": today(), "event": event, **detail})
    unit["updated_in"] = version


def _ref_key(ref: dict[str, Any]) -> tuple:
    return (ref["source"], ref.get("anchor"), ref.get("chapter"), ref.get("section"))


# --- planning --------------------------------------------------------------


def build_plan(
    library: Path,
    proposal: dict[str, Any],
    base: Path,
    *,
    reprocess: bool = False,
    allow_duplicate: bool = False,
    allow_near_duplicates: bool = False,
) -> dict[str, Any]:
    """Validate a proposal against the library and list every change it implies.

    Raises LibraryError listing all problems; nothing is written.
    """
    errors: list[str] = []
    mode, operation = proposal.get("mode"), proposal.get("operation")
    if mode not in MODES:
        errors.append(f"'mode' must be one of {MODES}")
    if operation not in OPERATIONS:
        errors.append(f"'operation' must be one of {OPERATIONS}")
    if errors:
        raise LibraryError(errors)

    existing = load_library(library)
    known_sources = {sid: src for state in existing.values() for sid, src in state["sources"].items()}
    by_sha = {src["sha256"]: src for src in known_sources.values()}

    # Sources: a file already in the library keeps its id and registry record.
    source_ids: dict[str, str] = {}
    sources: dict[str, dict[str, Any]] = dict(known_sources)
    evidence: dict[str, Any] = {}
    for index, entry in enumerate(as_list(proposal.get("sources"))):
        try:
            record, text = prepare_source(entry, base)
        except (OSError, ValueError) as exc:
            errors.append(f"sources[{index}]: {exc}")
            continue
        record = by_sha.get(record["sha256"], record)
        sources[record["id"]] = record
        evidence[record["id"]] = text
        source_ids[str(entry.get("key") or record["id"])] = record["id"]

    def resolve_source(name: Any) -> str | None:
        return source_ids.get(str(name)) or (str(name) if str(name) in sources else None)

    # Skills.
    changes: list[dict[str, Any]] = []

    def change(kind: str, skill: str, summary: str, **payload: Any) -> dict[str, Any]:
        entry = {"id": f"chg-{len(changes) + 1:03d}", "kind": kind, "skill": skill, "summary": summary, "requires": [], **payload}
        changes.append(entry)
        return entry

    new_skills: dict[str, dict[str, Any]] = {}
    create_change: dict[str, str] = {}
    spec_changes: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for index, entry in enumerate(as_list(proposal.get("skills"))):
        slug = entry.get("slug")
        where = f"skills[{index}] ({slug})"
        if not is_slug(slug):
            errors.append(f"{where}: 'slug' must be lowercase-hyphenated, at most 64 characters")
            continue
        spec = {k: entry[k] for k in SPEC_KEYS if k in entry}
        if slug in existing:
            if operation == "create":
                errors.append(f"{where}: skill already exists; use operation 'evolve' to enrich it")
            elif existing[slug]["meta"]["mode"] != mode:
                errors.append(f"{where}: skill was built in mode '{existing[slug]['meta']['mode']}', not '{mode}'")
            elif spec or any(k in entry for k in ("title", "competency", "description")):
                spec_changes.append((change("update-spec", slug, "revise operating instructions"), entry))
            continue
        if operation == "evolve":
            if mode == "book":
                errors.append(f"{where}: book+evolve enriches the existing book skill; it does not add skills")
            if not str(entry.get("justification", "")).strip():
                errors.append(f"{where}: a new skill during evolve needs a 'justification' (why no existing skill fits)")
        for key in ("title", "competency", "description"):
            if not str(entry.get(key, "")).strip():
                errors.append(f"{where}: missing '{key}'")
        if len(str(entry.get("description", ""))) > 1024:
            errors.append(f"{where}: 'description' exceeds 1024 characters")
        for key in REQUIRED_SPEC:
            if not as_list(entry.get(key)):
                errors.append(f"{where}: missing '{key}'")
        scope = copy.deepcopy(entry.get("scope")) if isinstance(entry.get("scope"), dict) else None
        if scope and scope.get("source") is not None:
            scope["source"] = resolve_source(scope["source"])
            if scope["source"] is None:
                errors.append(f"{where}: scope.source is not a known source")
        if mode == "chapter" and not (scope and scope.get("source") and (scope.get("chapters") or scope.get("lines") or scope.get("pages"))):
            errors.append(f"{where}: chapter mode needs 'scope' with 'source' and 'chapters', 'lines' or 'pages'")
        meta = {
            "slug": slug, "title": str(entry.get("title", "")).strip(), "competency": str(entry.get("competency", "")).strip(),
            "description": str(entry.get("description", "")).strip(), "mode": mode, "scope": scope, "version": 0,
            "created_on": today(), "updated_on": today(), "depends_on": [str(s) for s in as_list(entry.get("depends_on"))],
            "spec": spec, "changelog": [],
        }
        if not allow_duplicate and all(k in entry for k in ("title", "competency")):
            for other, other_meta in [(s, st["meta"]) for s, st in existing.items()] + list(new_skills.items()):
                score = similarity(skill_signature(meta), skill_signature(other_meta))
                if score >= DUPLICATE_SKILL_THRESHOLD:
                    errors.append(f"{where}: looks like a duplicate of '{other}' (similarity {score:.2f}); enrich that skill or pass --allow-duplicate")
        new_skills[slug] = meta
        create_change[slug] = change("create-skill", slug, f"new skill: {meta['competency']}", justification=entry.get("justification"))["id"]

    if operation == "create":
        if not new_skills and not errors:
            errors.append("create needs at least one entry in 'skills'")
        if mode == "book" and len(new_skills) > 1:
            errors.append("book mode creates exactly one skill; use chapter or competency mode for several")
    all_slugs = set(existing) | set(new_skills)

    def meta_of(slug: str) -> dict[str, Any]:
        return new_skills[slug] if slug in new_skills else existing[slug]["meta"]

    def holders(uid: str) -> list[str]:
        return [s for s, st in existing.items() if uid in st["units"]]

    # Units.
    raw_units = as_list(proposal.get("units"))
    relationships = as_list(proposal.get("relationships"))
    keys = [str(u.get("key")) for u in raw_units]
    if len(set(keys)) != len(keys) or any(not u.get("key") for u in raw_units):
        errors.append("every unit needs a unique 'key'")
    for index, rel in enumerate(relationships):
        if rel.get("type") not in RELATION_TYPES:
            errors.append(f"relationships[{index}]: 'type' must be one of {RELATION_TYPES}")
    if errors:
        raise LibraryError(errors)

    outgoing: dict[str, list[dict[str, Any]]] = {}
    for rel in relationships:
        outgoing.setdefault(str(rel.get("from")), []).append(rel)

    uid_of: dict[str, str] = {}
    prepared: dict[str, dict[str, Any]] = {}
    for unit in raw_units:
        key = str(unit["key"])
        where = f"unit '{key}'"
        statement = str(unit.get("statement", "")).strip()
        origin = unit.get("origin")
        if not statement:
            errors.append(f"{where}: empty 'statement'")
        if unit.get("type") not in UNIT_TYPES:
            errors.append(f"{where}: 'type' must be one of {UNIT_TYPES}")
        if origin not in ORIGINS:
            errors.append(f"{where}: 'origin' must be one of {ORIGINS}")
            continue
        targets = [str(s) for s in as_list(unit.get("skills"))]
        if not targets:
            errors.append(f"{where}: needs at least one target in 'skills'")
        for slug in targets:
            if slug not in all_slugs:
                errors.append(f"{where}: target skill '{slug}' is neither in the library nor in this proposal")
        refs = []
        for ref in as_list(unit.get("sources")):
            sid = resolve_source(ref.get("source"))
            if sid is None:
                errors.append(f"{where}: unknown source '{ref.get('source')}'")
                continue
            try:
                refs.append(verify_reference(ref, sid, evidence.get(sid)))
            except ValueError as exc:
                errors.append(f"{where}: {exc}")
        derived = [str(d) for d in as_list(unit.get("derived_from"))]
        distinct = {r["source"] for r in refs}
        if origin == "source-derived" and not refs:
            errors.append(f"{where}: 'source-derived' needs at least one source reference")
        if origin == "multi-source-synthesis" and len(distinct) < 2 and len(derived) < 2:
            errors.append(f"{where}: 'multi-source-synthesis' needs two sources or two 'derived_from' units")
        if origin == "ai-inference" and not derived:
            errors.append(f"{where}: 'ai-inference' must name the units it was inferred from in 'derived_from'")
        if origin == "empirically-validated" and not (refs or str(unit.get("evidence", "")).strip()):
            errors.append(f"{where}: 'empirically-validated' needs 'evidence' or a source reference")

        equivalents = [r for r in outgoing.get(key, []) if r["type"] == "equivalent"]
        target_unit = None
        if len(equivalents) > 1:
            errors.append(f"{where}: declared equivalent to several units; they must first be merged with each other")
        elif equivalents:
            target_unit = str(equivalents[0].get("to"))
            if target_unit in keys:
                errors.append(f"{where}: two equivalent rules in one proposal must be written as one unit with several source references")
            elif not holders(target_unit):
                errors.append(f"{where}: equivalent target '{target_unit}' is not in the library")
        uid_of[key] = target_unit or unit_id(distinct, origin, statement)
        prepared[key] = {
            "key": key, "type": unit.get("type"), "statement": statement, "origin": origin, "refs": refs,
            "context": unit.get("context"), "borrowed": bool(unit.get("borrowed")), "evidence": unit.get("evidence"),
            "derived_from": derived, "derived_keys": list(derived), "locked": bool(unit.get("locked")), "skills": targets,
            "equivalent_to": target_unit, "merged_statement": (equivalents[0].get("merged_statement") if equivalents else None),
        }

    def resolve_unit(name: Any) -> str | None:
        name = str(name)
        return uid_of.get(name) or (name if holders(name) else None)

    for key, unit in prepared.items():
        resolved = []
        for name in unit["derived_from"]:
            uid = resolve_unit(name)
            if uid is None:
                errors.append(f"unit '{key}': 'derived_from' names unknown unit '{name}'")
            else:
                resolved.append(uid)
        unit["derived_from"] = resolved
    if errors:
        raise LibraryError(errors)

    # Unit changes per target skill.
    unit_change: dict[tuple[str, str], dict[str, Any]] = {}
    planned: dict[str, set[str]] = {s: set(st["units"]) for s, st in existing.items()}
    for slug in new_skills:
        planned[slug] = set()
    for key, unit in prepared.items():
        uid = uid_of[key]
        used = {r["source"] for r in unit["refs"]}
        for slug in unit["skills"]:
            state = existing.get(slug)
            requires = [create_change[slug]] if slug in create_change else []
            if state and used and used <= set(state["sources"]) and not reprocess:
                entry = change("skip", slug, f"'{key}': its source is already integrated here (use --reprocess to redo it)", unit_id=uid)
            elif unit["equivalent_to"]:
                current = state["units"].get(uid) if state else None
                have = {_ref_key(r) for r in current["sources"]} if current else set()
                if current and not unit["merged_statement"] and all(_ref_key(r) in have for r in unit["refs"]):
                    entry = change("skip", slug, f"'{key}': already merged into [{uid}]", unit_id=uid)
                else:
                    template = existing[holders(uid)[0]]["units"][uid]
                    entry = change("merge-unit", slug, f"'{key}' is the same rule as [{uid}]: add its sources", unit_id=uid, unit=unit, template=template, shared_from=holders(uid)[0])
            elif state and uid in state["units"] and state["units"][uid]["status"] != "retired":
                entry = change("skip", slug, f"'{key}': identical unit [{uid}] already present", unit_id=uid)
            else:
                entry = change("add-unit", slug, f"[{uid}] {unit['statement']}", unit_id=uid, unit=unit)
            entry["requires"] = requires
            unit_change[(key, slug)] = entry
            if entry["kind"] != "skip":
                planned[slug].add(uid)

    # A unit derived from a unit that was not integrated is not integrated either.
    settled = False
    while not settled:
        settled = True
        for (key, slug), entry in unit_change.items():
            if entry["kind"] == "skip":
                continue
            orphaned = [k for k in prepared[key]["derived_keys"] if (k, slug) in unit_change and unit_change[(k, slug)]["kind"] == "skip" and uid_of[k] not in planned[slug]]
            if orphaned:
                entry.update(kind="skip", summary=f"'{key}': derived from {', '.join(orphaned)}, which was not integrated here")
                planned[slug].discard(entry["unit_id"])
                settled = False

    # Scope (chapter mode), classification and near-duplicate guards.
    linked = {frozenset((uid_of.get(str(r.get("from")), str(r.get("from"))), uid_of.get(str(r.get("to")), str(r.get("to"))))) for r in relationships if r.get("to")}
    for (key, slug), entry in unit_change.items():
        if entry["kind"] != "add-unit":
            continue
        unit, meta = prepared[key], meta_of(slug)
        scope = meta.get("scope") or {}
        if meta["mode"] == "chapter" and not unit["borrowed"]:
            for ref in unit["refs"]:
                if ref["source"] != scope.get("source"):
                    continue
                chapters = [normalize(str(c)) for c in as_list(scope.get("chapters"))]
                chapter = normalize(str(ref["chapter"])) if ref.get("chapter") else None
                outside = bool(chapters and chapter and not any(c in chapter or chapter in c for c in chapters))
                if scope.get("lines") and ref.get("lines"):
                    outside = outside or not (scope["lines"][0] <= ref["lines"][0] <= scope["lines"][1])
                if outside:
                    errors.append(f"unit '{key}' -> '{slug}': cited passage ({ref.get('chapter')}) is outside the skill's scope; set 'borrowed': true if it is needed context")
        state = existing.get(slug)
        if state and operation == "evolve" and any(_live(u) for u in state["units"].values()) and not outgoing.get(key):
            errors.append(f"unit '{key}' -> '{slug}': evolve must classify every new unit against existing knowledge (add a relationship, or type 'unique')")
        if allow_near_duplicates:
            continue
        rivals = [(u["id"], u["statement"]) for u in (state["units"].values() if state else []) if _live(u)]
        rivals += [(e["unit_id"], prepared[k]["statement"]) for (k, s), e in unit_change.items() if s == slug and e["kind"] == "add-unit" and k < key]
        for other_id, other_text in rivals:
            score = similarity(unit["statement"], other_text)
            if score >= NEAR_DUPLICATE_THRESHOLD and frozenset((entry["unit_id"], other_id)) not in linked:
                errors.append(f"unit '{key}' -> '{slug}': near-identical to [{other_id}] (similarity {score:.2f}) but no relationship is declared; classify it (equivalent, extends, ...) or pass --allow-near-duplicates")

    # Relationships.
    for index, rel in enumerate(relationships):
        rtype, where = rel["type"], f"relationships[{index}]"
        if rtype == "equivalent":
            continue
        from_id = resolve_unit(rel.get("from"))
        if from_id is None:
            errors.append(f"{where}: unknown 'from' unit '{rel.get('from')}'")
            continue
        if rtype == "unique":
            if rel.get("to") or len(outgoing.get(str(rel.get("from")), [])) > 1:
                errors.append(f"{where}: 'unique' means no counterpart; it takes no 'to' and no sibling relationship")
            to_id = None
        else:
            to_id = resolve_unit(rel.get("to"))
            if to_id is None:
                errors.append(f"{where}: unknown 'to' unit '{rel.get('to')}'")
                continue
            if not str(rel.get("rationale", "")).strip():
                errors.append(f"{where}: '{rtype}' needs a 'rationale'")
        if rtype in ("alternative", "context-dependent") and not str(rel.get("selection_criteria", "")).strip():
            errors.append(f"{where}: '{rtype}' needs 'selection_criteria' (when to choose which)")
        resolution = None
        if rtype == "conflicting":
            resolution = rel.get("resolution") or {}
            if resolution.get("status") not in ("resolved", "unresolved"):
                errors.append(f"{where}: conflict needs resolution.status 'resolved' or 'unresolved'")
            for field in ("assumptions", "conditions", "consequences"):
                if not str(resolution.get(field, "")).strip():
                    errors.append(f"{where}: conflict needs resolution.{field}")
            if resolution.get("status") == "resolved" and not str(resolution.get("basis", "")).strip():
                errors.append(f"{where}: a resolved conflict needs resolution.basis (what in the material settles it)")
        key = str(rel.get("from"))
        hosts = prepared[key]["skills"] if key in prepared else holders(from_id)
        for slug in hosts:
            if from_id not in planned[slug]:
                continue
            to_skill = None
            if to_id and to_id not in planned[slug]:
                elsewhere = [s for s in planned if to_id in planned[s]]
                if not elsewhere:
                    errors.append(f"{where}: 'to' unit [{to_id}] is not part of any skill after this plan")
                    continue
                to_skill = elsewhere[0]
            rid = relationship_id(from_id, to_id, rtype)
            if slug in existing and any(r["id"] == rid for r in existing[slug]["relationships"]):
                continue
            requires = [e["id"] for (k, s), e in unit_change.items() if s == slug and e["kind"] != "skip" and uid_of[k] in (from_id, to_id)]
            if key in prepared and unit_change[(key, slug)]["kind"] == "skip":
                continue
            entry = change(
                "add-relationship", slug, f"[{from_id}] {rtype}" + (f" [{to_id}]" if to_id else ""),
                relationship={
                    "id": rid, "from": from_id, "to": to_id, "to_skill": to_skill, "type": rtype,
                    "rationale": rel.get("rationale"), "selection_criteria": rel.get("selection_criteria"),
                    "resolution": resolution, "status": "active",
                },
            )
            entry["requires"] = requires

    # Reprocess: units of a re-read source that the new reading no longer contains.
    if reprocess:
        for slug, state in existing.items():
            redone = set(source_ids.values()) & set(state["sources"])
            kept = {uid_of[k] for k, u in prepared.items() if slug in u["skills"]}
            for uid, unit in state["units"].items():
                cited = {r["source"] for r in unit.get("sources", [])}
                if cited and cited <= redone and uid not in kept and _live(unit) and not unit.get("locked") and unit["origin"] == "source-derived":
                    change("retire-unit", slug, f"[{uid}] no longer produced by the re-read source", unit_id=uid)

    # Operating instructions: unit references become ids.
    for entry, raw in spec_changes + [({"skill": s}, None) for s in new_skills]:
        slug = entry["skill"]
        spec_source = raw if raw is not None else meta_of(slug)["spec"]
        spec = {}
        for field in SPEC_KEYS:
            if field not in spec_source:
                continue
            items = []
            for item in as_list(spec_source[field]):
                try:
                    item = spec_item(item)
                except LibraryError as exc:
                    errors.extend(exc.problems)
                    continue
                ids = []
                for name in item["units"]:
                    uid = resolve_unit(name)
                    if uid is None or uid not in planned[slug]:
                        errors.append(f"skill '{slug}' {field}: references unit '{name}' that is not in this skill")
                    else:
                        ids.append(uid)
                items.append({"text": item["text"], "units": ids})
            spec[field] = items
        if raw is None:
            meta_of(slug)["spec"] = spec
        else:
            entry["spec"] = spec
            entry["meta"] = {k: str(raw[k]).strip() for k in ("title", "competency", "description") if k in raw}

    if errors:
        raise LibraryError(errors)
    return {
        "mode": mode, "operation": operation, "changes": changes, "sources": sources, "existing": existing,
        "new_skills": new_skills, "decisions": [str(d) for d in as_list(proposal.get("decisions"))],
        "proposal_sha256": text_sha256(json.dumps(proposal, sort_keys=True, ensure_ascii=False)),
    }


# --- applying --------------------------------------------------------------


def select_changes(changes: list[dict[str, Any]], accept: Any = None, reject: Any = None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split into (applied, rejected). A change falls with anything it requires."""
    by_id = {c["id"]: c for c in changes}
    unknown = (set(accept or []) | set(reject or [])) - set(by_id)
    if unknown:
        raise LibraryError(f"unknown change id(s): {sorted(unknown)}")
    live = [c for c in changes if c["kind"] != "skip"]
    rejected = set(reject or [])
    if accept is not None:
        wanted = set(accept)
        frontier = list(wanted)
        while frontier:
            for need in by_id[frontier.pop()]["requires"]:
                if need not in wanted:
                    wanted.add(need)
                    frontier.append(need)
        rejected |= {c["id"] for c in live if c["id"] not in wanted}
    grown = True
    while grown:
        grown = False
        for c in live:
            if c["id"] not in rejected and set(c["requires"]) & rejected:
                rejected.add(c["id"])
                grown = True
    return [c for c in live if c["id"] not in rejected], [c for c in live if c["id"] in rejected]


def _stored_unit(uid: str, unit: dict[str, Any], version: int) -> dict[str, Any]:
    stored = {
        "id": uid, "type": unit["type"], "statement": unit["statement"], "origin": unit["origin"], "status": "active",
        "sources": unit["refs"], "context": unit["context"], "borrowed": unit["borrowed"], "evidence": unit["evidence"],
        "derived_from": unit["derived_from"], "locked": unit["locked"], "created_in": version, "updated_in": version, "history": [],
    }
    _event(stored, version, "created", origin=unit["origin"])
    return stored


def _apply_change(state: dict[str, Any], change: dict[str, Any], sources: dict[str, Any], version: int, notes: list[str]) -> None:
    kind = change["kind"]
    if kind == "update-spec":
        state["meta"]["spec"].update(change["spec"])
        state["meta"].update(change["meta"])
    elif kind == "add-unit":
        uid, old = change["unit_id"], state["units"].get(change["unit_id"])
        state["units"][uid] = _stored_unit(uid, change["unit"], version)
        if old is not None:
            state["units"][uid]["history"] = old.get("history", []) + [{"version": version, "date": today(), "event": "restored"}]
            state["units"][uid]["created_in"] = old["created_in"]
        for ref in change["unit"]["refs"]:
            state["sources"][ref["source"]] = sources[ref["source"]]
    elif kind == "merge-unit":
        uid, incoming = change["unit_id"], change["unit"]
        if uid not in state["units"]:
            shared = copy.deepcopy(change["template"])
            shared["created_in"] = version
            _event(shared, version, "shared", from_skill=change["shared_from"])
            state["units"][uid] = shared
            for ref in shared["sources"]:
                state["sources"][ref["source"]] = sources[ref["source"]]
        unit = state["units"][uid]
        have = {_ref_key(r) for r in unit["sources"]}
        added = [r for r in incoming["refs"] if _ref_key(r) not in have]
        if added:
            unit["sources"].extend(added)
            for ref in added:
                state["sources"][ref["source"]] = sources[ref["source"]]
            _event(unit, version, "sources-added", sources=sorted({r["source"] for r in added}), note="equivalent rule found in another source")
        merged = incoming.get("merged_statement")
        if merged and merged.strip() != unit["statement"]:
            if unit.get("locked"):
                notes.append(f"[{uid}] is locked: kept its wording, added the new source only")
            else:
                _event(unit, version, "statement-revised", previous=unit["statement"], previous_origin=unit["origin"], sources=sorted({r["source"] for r in incoming["refs"]}))
                unit["statement"], unit["origin"] = merged.strip(), "multi-source-synthesis"
    elif kind == "add-relationship":
        rel = change["relationship"]
        state["relationships"].append({**rel, "created_in": version})
        if rel["type"] == "supersedes" and rel["to"] in state["units"]:
            old = state["units"][rel["to"]]
            if old.get("locked"):
                notes.append(f"[{old['id']}] is locked: recorded as superseded by [{rel['from']}] but left active")
            else:
                old["status"], old["superseded_by"] = "superseded", rel["from"]
                _event(old, version, "superseded", by=rel["from"])
        if rel.get("rationale"):
            notes.append(f"[{rel['from']}] {rel['type']} [{rel['to']}]: {rel['rationale']}")
    elif kind == "retire-unit":
        unit = state["units"][change["unit_id"]]
        unit["status"] = "retired"
        _event(unit, version, "retired", reason=change["summary"])


def _prune_spec(state: dict[str, Any]) -> list[str]:
    """Drop instruction references to units that are no longer usable."""
    lost = []
    for field, items in state["meta"]["spec"].items():
        for item in items:
            if not isinstance(item, dict):
                continue
            gone = [u for u in item["units"] if u not in state["units"] or not _live(state["units"][u])]
            if gone:
                item["units"] = [u for u in item["units"] if u not in gone]
                lost.append(f"{field}: “{item['text']}” lost support from {', '.join(gone)}")
    return lost


def _changed(diff: dict[str, Any]) -> bool:
    return any(diff[k] for k in ("units_added", "units_changed", "units_withdrawn", "units_needing_review", "relationships_added", "sources_added", "sources_removed"))


def apply_plan(
    library: Path,
    plan: dict[str, Any],
    *,
    accept: Any = None,
    reject: Any = None,
    dry_run: bool = False,
    overwrite_manual: bool = False,
) -> dict[str, Any]:
    applied, rejected = select_changes(plan["changes"], accept, reject)
    skipped = [c for c in plan["changes"] if c["kind"] == "skip"]
    reports: dict[str, Any] = {}
    for slug in dict.fromkeys(c["skill"] for c in applied):
        mine = [c for c in applied if c["skill"] == slug]
        before = plan["existing"].get(slug)
        if before is None:
            if not any(c["kind"] == "create-skill" for c in mine):
                continue
            state = {"meta": copy.deepcopy(plan["new_skills"][slug]), "sources": {}, "units": {}, "relationships": []}
        else:
            state = copy.deepcopy(before)
        version = state["meta"]["version"] + 1
        notes: list[str] = []
        for entry in mine:
            _apply_change(state, entry, plan["sources"], version, notes)
        lost = _prune_spec(state)
        diff = diff_states(before, state)
        spec_changed = before is not None and before["meta"]["spec"] != state["meta"]["spec"]
        if before is not None and not _changed(diff) and not spec_changed:
            continue
        state["meta"]["version"], state["meta"]["updated_on"] = version, today()
        report = {
            "skill": slug, "version": version, "date": today(), "operation": f"{plan['mode']}+{plan['operation']}",
            "proposal_sha256": plan["proposal_sha256"], **diff,
            "decisions": notes + plan["decisions"] + lost,
            "changes_applied": [{"id": c["id"], "kind": c["kind"], "summary": c["summary"]} for c in mine],
            "changes_rejected": [{"id": c["id"], "summary": c["summary"]} for c in rejected if c["skill"] == slug],
            "changes_skipped": [c["summary"] for c in skipped if c["skill"] == slug],
        }
        if not dry_run:
            save_skill(library / slug, state, report, overwrite_manual)
        reports[slug] = report
    if reports and not dry_run:
        rebuild_registry(library)
    return {
        "dry_run": dry_run, "mode": plan["mode"], "operation": plan["operation"], "no_op": not reports, "skills": reports,
        "changes": [{"id": c["id"], "kind": c["kind"], "skill": c["skill"], "summary": c["summary"], "requires": c["requires"]} for c in plan["changes"]],
        "skipped": [f"{c['skill']}: {c['summary']}" for c in skipped],
    }


# --- removing a source -----------------------------------------------------


def remove_source(library: Path, src_id: str, skill: str | None = None, dry_run: bool = False) -> dict[str, Any]:
    """Withdraw a source and recompute everything that depended on it.

    Units left without support are retired; syntheses that lost an input are
    marked `needs-review` (rewording them is the agent's job); rules the source
    had superseded come back.
    """
    reports: dict[str, Any] = {}
    states = load_library(library)
    if skill is not None and skill not in states:
        raise LibraryError(f"no skill '{skill}' in {library}")
    for slug, before in states.items():
        if (skill and slug != skill) or src_id not in before["sources"]:
            continue
        state = copy.deepcopy(before)
        version = state["meta"]["version"] + 1
        title = state["sources"].pop(src_id)["title"]
        for unit in state["units"].values():
            cited = [r for r in unit.get("sources", []) if r["source"] == src_id]
            if not cited or unit["status"] == "retired":
                continue
            unit["sources"] = [r for r in unit["sources"] if r["source"] != src_id]
            revised = [h for h in unit.get("history", []) if h["event"] == "statement-revised" and src_id in h.get("sources", [])]
            if not unit["sources"] and not unit.get("derived_from") and unit["origin"] != "user-defined":
                unit["status"] = "retired"
                _event(unit, version, "retired", reason=f"only source removed: {src_id}")
            elif revised or unit["origin"] == "multi-source-synthesis":
                unit["status"] = "needs-review"
                _event(unit, version, "needs-review", reason=f"wording drew on removed source {src_id}", previous=revised[-1]["previous"] if revised else None)
            else:
                _event(unit, version, "source-removed", source=src_id)
        moved = True
        while moved:
            moved = False
            for unit in state["units"].values():
                inputs = unit.get("derived_from") or []
                if not inputs or unit["status"] == "retired":
                    continue
                dead = [u for u in inputs if u in state["units"] and state["units"][u]["status"] == "retired"]
                if len(dead) == len(inputs) and not unit["sources"]:
                    unit["status"] = "retired"
                    _event(unit, version, "retired", reason="every unit it was derived from is gone")
                    moved = True
                elif dead and unit["status"] != "needs-review":
                    unit["status"] = "needs-review"
                    _event(unit, version, "needs-review", reason=f"derived from withdrawn {', '.join(dead)}")
                    moved = True
        for unit in state["units"].values():
            by = unit.get("superseded_by")
            if unit["status"] == "superseded" and by in state["units"] and state["units"][by]["status"] == "retired":
                unit["status"] = "active"
                unit.pop("superseded_by")
                _event(unit, version, "restored", reason=f"superseding unit {by} was withdrawn")
        for rel in state["relationships"]:
            ends = [state["units"].get(rel["from"]), state["units"].get(rel["to"]) if rel.get("to") else None]
            if any(u is not None and u["status"] == "retired" for u in ends):
                rel["status"] = "inactive"
        lost = _prune_spec(state)
        state["meta"]["version"], state["meta"]["updated_on"] = version, today()
        report = {
            "skill": slug, "version": version, "date": today(), "operation": f"remove-source {src_id}",
            **diff_states(before, state),
            "decisions": [f"Removed “{title}”. Units marked needs-review must be re-synthesised from the remaining sources."] + lost,
        }
        if not dry_run:
            save_skill(library / slug, state, report)
        reports[slug] = report
    if not reports:
        raise LibraryError(f"source '{src_id}' is not used by " + (f"skill '{skill}'" if skill else "any skill"))
    if not dry_run:
        rebuild_registry(library)
    return {"dry_run": dry_run, "source": src_id, "skills": reports}


# --- read-only helpers for the agent ---------------------------------------


def candidates(library: Path, proposal: dict[str, Any], top: int = 3) -> list[dict[str, Any]]:
    """Lexical shortlist: which existing units and skills each new unit may touch.

    Keeps the agent from comparing every pair; the semantic call stays with it.
    """
    states = load_library(library)
    out = []
    for unit in as_list(proposal.get("units")):
        text = str(unit.get("statement", ""))
        scored = sorted(
            ((similarity(text, u["statement"]), slug, u) for slug, st in states.items() for u in st["units"].values() if _live(u)),
            key=lambda row: (-row[0], row[1], row[2]["id"]),
        )
        skills = sorted(((similarity(text + " " + str(unit.get("context") or ""), skill_signature(st["meta"]) + " " + st["meta"]["description"]), slug) for slug, st in states.items()), reverse=True)
        out.append({
            "key": unit.get("key"), "statement": text,
            "similar_units": [{"skill": slug, "unit": u["id"], "score": round(score, 2), "statement": u["statement"]} for score, slug, u in scored[:top] if score > 0],
            "likely_skills": [{"skill": slug, "score": round(score, 2)} for score, slug in skills[:top] if score > 0],
        })
    return out


def explain(library: Path, skill: str, uid: str) -> dict[str, Any]:
    """Provenance chain of one unit: source -> passage -> unit -> synthesis -> instruction."""
    state = load_skill(library / skill)
    unit = state["units"].get(uid)
    if unit is None:
        raise LibraryError(f"skill '{skill}' has no unit '{uid}'")
    used_in = [f"{field}: {item['text']}" for field, items in state["meta"]["spec"].items() for item in items if isinstance(item, dict) and uid in item["units"]]
    return {
        "unit": {k: unit.get(k) for k in ("id", "type", "statement", "origin", "status", "context")},
        "is_original_author_method": unit["origin"] == "source-derived" and len({r["source"] for r in unit["sources"]}) == 1,
        "sources": [{**ref, "title": state["sources"][ref["source"]]["title"], "authors": state["sources"][ref["source"]]["authors"]} for ref in unit["sources"] if ref["source"] in state["sources"]],
        "derived_from": [{"id": d, "statement": state["units"][d]["statement"] if d in state["units"] else None} for d in unit.get("derived_from") or []],
        "synthesised_into": [u["id"] for u in state["units"].values() if uid in (u.get("derived_from") or [])],
        "relationships": [r for r in state["relationships"] if uid in (r["from"], r.get("to"))],
        "used_in_instructions": used_in,
        "history": unit.get("history", []),
    }
