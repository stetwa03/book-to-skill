"""Render a skill state into Agent Skills files (progressive disclosure).

`SKILL.md` carries only the operating instructions and pointers. Knowledge
lives in `references/*.md`, loaded on demand; source metadata lives in
`knowledge/*.json`, read only to answer provenance questions. Every rendered
file is a list of named blocks so a later evolve can replace exactly the
blocks it owns and leave user-written text alone.
"""

from __future__ import annotations

from typing import Any

from .model import spec_item

ORIGIN_LABEL = {
    "source-derived": "from source",
    "multi-source-synthesis": "AI synthesis of several sources, not any single author's original framework",
    "ai-inference": "AI inference, not stated in a source",
    "user-defined": "user-defined",
    "empirically-validated": "validated in practice",
}

REFERENCE_FILES = (
    ("references/principles.md", "Principles, definitions and constraints",
     ("principle", "heuristic", "mental-model", "definition", "constraint", "anti-pattern")),
    ("references/procedures.md", "Techniques, procedure steps and validation methods",
     ("technique", "procedure-step", "validation-method")),
    ("references/frameworks.md", "Frameworks", ("framework",)),
    ("references/decision-rules.md", "Decision criteria", ("decision-criterion",)),
    ("references/examples.md", "Examples", ("example",)),
)

Blocks = list  # list[tuple[str, str]]


def source_label(source: dict[str, Any]) -> str:
    authors = source.get("authors") or []
    who = authors[0].split()[-1] if authors else source["title"]
    if len(authors) > 1:
        who += " et al."
    year = f" ({source['year']})" if source.get("year") else ""
    edition = f", {source['edition']} ed." if source.get("edition") else ""
    return f"{who}{year}{edition}"


def cite(ref: dict[str, Any], sources: dict[str, Any]) -> str:
    source = sources.get(ref["source"])
    label = source_label(source) if source else ref["source"]
    parts = [label]
    if ref.get("chapter"):
        parts.append(f"ch. “{ref['chapter']}”")
    if ref.get("section"):
        parts.append(f"sec. “{ref['section']}”")
    if ref.get("pages"):
        parts.append("p. " + ", ".join(str(p) for p in ref["pages"]))
    if ref.get("locator_status") == "verified" and not (ref.get("chapter") or ref.get("pages")):
        parts.append(f"extracted text l. {ref['lines'][0]}")
    if ref.get("locator_status") != "verified":
        parts.append("exact locator unavailable")
    return ", ".join(parts)


def unit_line(unit: dict[str, Any], sources: dict[str, Any]) -> str:
    flags = [unit["type"], ORIGIN_LABEL[unit["origin"]]]
    if unit.get("borrowed"):
        flags.append("context borrowed from outside this skill's scope")
    if unit["status"] == "needs-review":
        flags.append("NEEDS REVIEW: a source it relied on was removed")
    line = f"- **[{unit['id']}]** {unit['statement'].strip()} *({'; '.join(flags)})*"
    if unit.get("sources"):
        line += "\n  - Sources: " + "; ".join(cite(r, sources) for r in unit["sources"])
    if unit.get("derived_from"):
        line += "\n  - Derived from: " + ", ".join(f"[{u}]" for u in unit["derived_from"])
    if unit.get("context"):
        line += f"\n  - Applies when: {unit['context']}"
    if unit.get("evidence"):
        line += f"\n  - Evidence: {unit['evidence']}"
    return line


def _visible(state: dict[str, Any]) -> list[dict[str, Any]]:
    return [u for u in state["units"].values() if u["status"] in ("active", "needs-review")]


def _items(values: Any) -> str:
    lines = []
    for raw in values or []:
        item = spec_item(raw)
        refs = " " + " ".join(f"[{u}]" for u in item["units"]) if item["units"] else ""
        lines.append(f"- {item['text']}{refs}")
    return "\n".join(lines)


def _numbered(values: Any) -> str:
    lines = []
    for number, raw in enumerate(values or [], start=1):
        item = spec_item(raw)
        refs = " " + " ".join(f"[{u}]" for u in item["units"]) if item["units"] else ""
        lines.append(f"{number}. {item['text']}{refs}")
    return "\n".join(lines)


def _relations(state: dict[str, Any], *types: str) -> list[dict[str, Any]]:
    return [r for r in state["relationships"] if r["type"] in types and r["status"] == "active"]


def _pair(rel: dict[str, Any], state: dict[str, Any]) -> str:
    def name(uid: str) -> str:
        unit = state["units"].get(uid)
        if unit is None:
            where = f" in skill `{rel['to_skill']}`" if rel.get("to_skill") else ""
            return f"[{uid}]{where}"
        return f"[{uid}] {unit['statement'].strip()}"

    return f"- {name(rel['from'])}\n  - **{rel['type']}** → {name(rel['to'])}\n  - Why: {rel['rationale']}"


def _comparison(state: dict[str, Any]) -> Blocks:
    blocks: Blocks = []
    sources = state["sources"]
    shared = [u for u in _visible(state) if len({r["source"] for r in u.get("sources", [])}) > 1]
    if shared:
        body = "\n".join(
            f"- **[{u['id']}]** {u['statement'].strip()}\n  - Agreed by: "
            + "; ".join(cite(r, sources) for r in u["sources"])
            for u in shared
        )
        blocks.append(("agreements", "## Where the sources agree\n\nOne rule, several sources.\n\n" + body))
    related = _relations(state, "complementary", "extends")
    if related:
        blocks.append(("complementary", "## Complementary and extending ideas\n\n" + "\n".join(_pair(r, state) for r in related)))
    choices = _relations(state, "alternative", "context-dependent")
    if choices:
        body = "\n".join(_pair(r, state) + f"\n  - Choose by: {r['selection_criteria']}" for r in choices)
        blocks.append(("alternatives", "## Alternative approaches and when to choose each\n\nBoth variants are kept. Do not blend them.\n\n" + body))
    replaced = _relations(state, "supersedes")
    if replaced:
        blocks.append(("superseded", "## Superseded rules\n\nThe older rule is kept for history, not for use.\n\n" + "\n".join(_pair(r, state) for r in replaced)))
    return blocks


def _conflicts(state: dict[str, Any]) -> Blocks:
    blocks: Blocks = []
    for rel in _relations(state, "conflicting"):
        res = rel["resolution"]
        status = "UNRESOLVED on the available material" if res["status"] == "unresolved" else "resolved"
        body = [
            f"## Conflict {rel['id']} ({status})",
            "",
            _pair(rel, state),
            f"- Assumptions of each side: {res['assumptions']}",
            f"- When each applies: {res['conditions']}",
            f"- Consequences of the choice: {res['consequences']}",
        ]
        if res["status"] == "resolved":
            body.append(f"- Basis for the resolution: {res['basis']}")
        else:
            body.append("- Not settled by the sources. State both positions to the user; do not invent a compromise.")
        blocks.append((rel["id"], "\n".join(body)))
    return blocks


def _source_index(state: dict[str, Any]) -> Blocks:
    blocks: Blocks = []
    for sid, src in sorted(state["sources"].items()):
        idents = ", ".join(f"{k.upper()} {v}" for k, v in sorted(src.get("identifiers", {}).items()))
        head = [
            f"## {src['title']}",
            "",
            f"- Id: `{sid}`; type: {src['type']}; authors: {', '.join(src.get('authors') or []) or 'not recorded'}"
            f"; year: {src.get('year') or 'not recorded'}; edition: {src.get('edition') or 'not recorded'}",
            f"- Identifiers: {idents or 'none recorded'}",
            f"- Added: {src['added_on']}; sha256: `{src['sha256'][:16]}…`",
            "",
        ]
        rows = []
        for unit in _visible(state):
            for ref in unit.get("sources", []):
                if ref["source"] == sid:
                    rows.append(f"- [{unit['id']}] {cite(ref, state['sources'])}")
        blocks.append((sid, "\n".join(head + (rows or ["- No active unit cites this source."]))))
    return blocks


def _skill_md(state: dict[str, Any], files: dict[str, Any]) -> dict[str, Any]:
    meta, spec = state["meta"], state["meta"]["spec"]
    blocks: Blocks = [
        ("overview", f"# {meta['title']}\n\n**Competency:** {meta['competency']}\n\n"
                     f"Version {meta['version']} · {len(state['sources'])} source(s) · mode `{meta['mode']}`"),
    ]

    def add(name: str, heading: str, body: str) -> None:
        if body.strip():
            blocks.append((name, f"## {heading}\n\n{body}"))

    when = _items(spec.get("activation"))
    if spec.get("not_for"):
        when += "\n\n**Do not use when:**\n\n" + _items(spec["not_for"])
    add("when", "When to use", when)
    inputs = _items(spec.get("inputs"))
    if spec.get("questions"):
        inputs += "\n\n**Ask the user if unknown:**\n\n" + _items(spec["questions"])
    add("inputs", "Required inputs", inputs)
    add("procedure", "Procedure", _numbered(spec.get("procedure")))
    decisions = _items(spec.get("decision_rules"))
    if spec.get("variants"):
        decisions += "\n\n**Variants:**\n\n" + _items(spec["variants"])
    add("decisions", "Decision rules and variants", decisions)
    outputs = _items(spec.get("outputs"))
    if spec.get("validation"):
        outputs += "\n\n**Check the result against:**\n\n" + _items(spec["validation"])
    add("outputs", "Expected results and validation", outputs)
    limits = _items(spec.get("pitfalls"))
    unresolved = [r for r in _relations(state, "conflicting") if r["resolution"]["status"] == "unresolved"]
    if unresolved:
        limits += f"\n- {len(unresolved)} unresolved conflict(s) between sources: read `references/conflicts.md` before advising on them."
    add("limits", "Limits and common mistakes", limits.strip())
    add("related", "Related skills", _items(spec.get("related_skills")))

    rows = [f"- `{path}`: {files[path]['about']}" for path in sorted(files) if path.startswith("references/")]
    refs = (
        "Bracketed ids such as `[ku-…]` point to knowledge units. Load a file only when the step needs it.\n\n"
        + "\n".join(rows)
        + "\n- `knowledge/*.json`: source registry, units and relationships. Read only to answer where a rule"
        " comes from, whether it is an author's method or an AI synthesis, or how it changed (`CHANGELOG.md`)."
    )
    add("references", "Reference material (load on demand)", refs)
    description = meta["description"].replace('"', "'")
    return {"frontmatter": f'---\nname: {meta["slug"]}\ndescription: "{description}"\n---', "blocks": blocks, "about": ""}


def render_skill(state: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Map relative path -> {'frontmatter', 'blocks', 'about'}; empty files are omitted."""
    files: dict[str, dict[str, Any]] = {}
    units = _visible(state)
    for path, title, types in REFERENCE_FILES:
        chosen = [u for u in units if u["type"] in types]
        if chosen:
            blocks = [("title", f"# {title}")] + [(u["id"], unit_line(u, state["sources"])) for u in chosen]
            files[path] = {"frontmatter": None, "blocks": blocks, "about": title.lower()}
    for path, title, about, blocks in (
        ("references/framework-comparison.md", "Framework comparison", "how the sources agree, complement and differ", _comparison(state)),
        ("references/conflicts.md", "Conflicts between sources", "contradictions, kept as they are", _conflicts(state)),
        ("references/source-index.md", "Source index", "every source and the units it supports", _source_index(state)),
    ):
        if blocks:
            files[path] = {"frontmatter": None, "blocks": [("title", f"# {title}")] + blocks, "about": about}
    files["SKILL.md"] = _skill_md(state, files)
    return files


def render_changelog_entry(report: dict[str, Any]) -> str:
    lines = [f"## v{report['version']} ({report['date']}): {report['operation']}", ""]
    for label, key in (("Added", "units_added"), ("Changed", "units_changed"), ("Withdrawn", "units_withdrawn"), ("Needs review", "units_needing_review")):
        for entry in report.get(key, []):
            lines.append(f"- {label}: [{entry['id']}] {entry['summary']}")
    for src in report.get("sources_added", []):
        lines.append(f"- New source: {src}")
    for src in report.get("sources_removed", []):
        lines.append(f"- Removed source: {src}")
    for key, label in (("conflicts_unresolved", "Unresolved conflict"), ("conflicts_resolved", "Resolved conflict")):
        for rel in report.get(key, []):
            lines.append(f"- {label}: {rel}")
    for note in report.get("decisions", []):
        lines.append(f"- Decision: {note}")
    for note in report.get("manual_edits_preserved", []):
        lines.append(f"- Kept manual edit: {note}")
    if len(lines) == 2:
        lines.append("- No knowledge change.")
    return "\n".join(lines)
