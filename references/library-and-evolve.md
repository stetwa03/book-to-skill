# Skill library: create and evolve (book, chapter, competency)

Load this file only when the user asks for a chapter skill, a competency skill,
a library of skills, or wants to enrich existing library skills with new
sources ("evolve"). The classic single-book conversion in `SKILL.md` is
unchanged and does not need this file.

## Two independent choices

| Organisation | `create` | `evolve` |
|---|---|---|
| `book` | one skill for a whole book or a coherent set of publications | enrich that skill from other sources, keeping each author's view distinguishable |
| `chapter` | one independent skill per selected chapter, section or page range | enrich a chapter skill from thematically related passages of other works (match by topic, never by chapter number or title) |
| `competency` | one skill per professional competency, regardless of chapter structure | route a new source into every competency it informs; add a skill only when nothing fits |

You do the reading and the judgement. The deterministic tool
`tools/skill_library.py` (beside `scripts/extract.py`) verifies every
reference against the source text, applies the changes, versions them and
renders the files. You never write `SKILL.md`, `references/` or `knowledge/`
of a library skill by hand: you write a **proposal** and the tool builds them.

```bash
LIB_TOOL="$(dirname "$SCRIPT_PATH")/../tools/skill_library.py"
LIBRARY="$SKILLS_HOME/<library-name>"        # one directory per library
```

## Workflow

1. **Extract** each source with `scripts/extract.py` (Steps 1–2 of `SKILL.md`),
   one run per source so chapter ranges stay per source. Add
   `--pdf-page-sidecar` for PDFs if page numbers matter. Keep each run's
   `Workdir`.
2. **Read in slices**, never the whole book in one context:
   `python3 "$LIB_TOOL" slice --text <full_text.txt> --metadata <metadata.json>`
   lists chapters; add `--chapters 2,5-7 [--exclude 6]`, `--lines 120-480` or
   `--pages 12-30 --pages-json <pdf_pages.json>` to read one part. For a large
   book, write one proposal fragment per chapter; the tool merges fragments.
3. **Evolve only: read what exists.** `"$LIBRARY/library.json"` lists every
   skill with its competency, sources and version. For the skills in play read
   `knowledge/knowledge-units.json` and `CHANGELOG.md`.
4. **Extract atomic knowledge units** from the new material: one rule,
   definition, technique, heuristic, mental model, procedure step, decision
   criterion, constraint or validation method per unit.
5. **Compare.** Run `candidates --library "$LIBRARY" --proposal <draft.json>`
   for a lexical shortlist of existing units and skills per new unit. The
   shortlist is a hint: different words can state the same rule and similar
   words can name different ideas. Decide by meaning.
6. **Plan.** For `competency` + `create`: list candidate competencies, judge
   scope, independence and practical use, find overlaps and dependencies, and
   show the proposed library structure. The user may approve, split, merge or
   exclude competencies. For `evolve`: decide which skills change and whether
   a new skill is justified.
7. **Preview.** `plan --library "$LIBRARY" --proposal <file>...` validates and
   prints every change with an id (`chg-001` …). Fix whatever it rejects in the
   proposal; do not work around a rejected reference. Show the user the preview.
8. **Apply** what the user approved:
   `apply --library "$LIBRARY" --proposal <file>... [--accept chg-001,chg-004 | --reject chg-007]`.
   A change falls together with any change it depends on.
9. **Validate**: `validate --library "$LIBRARY"`, then the existing
   `tools/scan_generated_skill.py` on each changed skill (Step 9.5).
10. **Report** the evolution report the tool printed: versions, added, changed
    and withdrawn units, new sources, resolved and unresolved conflicts,
    decisions, manual edits it preserved.

**Automatic mode.** If the user asks for no confirmations, skip the approval in
steps 6–8 and apply directly. Still show the full report afterwards.

## Proposal format

```json
{
  "mode": "competency",
  "operation": "evolve",
  "sources": [{
    "key": "vpd", "title": "…", "authors": ["…"], "year": 2014, "edition": null,
    "identifiers": {"isbn": "…", "doi": null, "url": null},
    "type": "book",
    "path": "/abs/original.pdf",
    "text_path": "<workdir>/full_text.txt",
    "metadata_path": "<workdir>/metadata.json",
    "pages_path": "<workdir>/pdf_pages.json"
  }],
  "skills": [{
    "slug": "value-proposition", "title": "…", "competency": "…", "description": "what it does and when to use it",
    "scope": {"source": "vpd", "chapters": ["…"]},
    "activation": ["…"], "not_for": ["…"], "inputs": ["…"], "questions": ["…"],
    "procedure": [{"text": "…", "units": ["u1"]}],
    "decision_rules": ["…"], "variants": ["…"], "outputs": ["…"], "validation": ["…"],
    "pitfalls": ["…"], "related_skills": ["…"], "depends_on": ["…"],
    "justification": "evolve only: why no existing skill fits"
  }],
  "units": [{
    "key": "u1", "skills": ["value-proposition"], "type": "principle",
    "statement": "One rule in your own words.",
    "origin": "source-derived",
    "sources": [{"source": "vpd", "section": "…", "quote": "short exact phrase from the source", "pages": [41]}],
    "context": "when the rule applies", "derived_from": [], "borrowed": false, "locked": false
  }],
  "relationships": [
    {"from": "u1", "to": "ku-3f2a…", "type": "alternative", "rationale": "…", "selection_criteria": "…"}
  ],
  "decisions": ["free-text integration decisions worth recording"]
}
```

- `type` of a source: `book`, `chapter`, `paper`, `framework`, `documentation`,
  `expert-notes`, `user-instruction`, `test-results`, `edition`. Material with
  no file can be given inline as `"text": "…"`.
- `skills` in `create`: every skill to build, with all instruction fields.
  In `evolve`: only skills whose instructions change, or new skills.
- Spec lines are a string or `{"text", "units"}`; `units` names the unit keys or
  ids the line rests on. Keep rules out of the instruction text: cite units.
- `scope` is required in `chapter` mode. A unit cited from outside the scope
  must set `"borrowed": true`; it is then rendered as borrowed context with its
  origin.
- Unit `type`: `principle`, `definition`, `technique`, `heuristic`,
  `mental-model`, `procedure-step`, `decision-criterion`, `constraint`,
  `validation-method`, `framework`, `example`, `anti-pattern`.

## Provenance rules (the tool enforces them)

- `quote` is a short locator anchor (at most 200 characters) copied exactly
  from the source. It must occur in the extracted text, otherwise the proposal
  is rejected. It is a locator, not a passage: never paste paragraphs.
- Do not state a chapter the tool can derive: with `metadata_path` the chapter
  is taken from the extractor's chapter ranges, and a wrong one is rejected.
- `pages` are accepted only with `pages_path` evidence showing the quote on
  that page. Without evidence leave pages out; never estimate them.
- No quote available (paraphrased idea spread over a chapter)? Omit `quote`.
  The reference is stored as `locator_status: "unavailable"` and shown as such.
- `origin` says how the unit came to be:
  - `source-derived`: stated by the source. Needs a source reference.
  - `multi-source-synthesis`: your merge of several sources. Needs two sources
    or two `derived_from` units. Never present it as an author's framework.
  - `ai-inference`: your own conclusion. Must name `derived_from` units.
  - `user-defined`: the user's rule. Usually `"locked": true`.
  - `empirically-validated`: confirmed in practice. Needs `evidence` or a
    reference to the test results.

## Relationships and what they do

Every new unit added to an existing skill during `evolve` must be classified.

| `type` | Meaning | Effect |
|---|---|---|
| `equivalent` | same rule in other words | no new unit: the existing unit gains the new source. Optional `merged_statement` rewords it (it then becomes a synthesis; the old wording stays in its history) |
| `complementary` | the rules complete each other | both kept, linked |
| `extends` | refines or details an existing rule | both kept, linked |
| `alternative` | another way to the same goal | both kept; `selection_criteria` required |
| `context-dependent` | each fits a different situation | both kept; `selection_criteria` required |
| `conflicting` | a real contradiction | both kept; `resolution` required |
| `supersedes` | replaces an earlier rule (new edition) | old unit marked superseded, kept in history |
| `unique` | no counterpart | new unit; takes no `to` |

All but `equivalent` and `unique` need a `rationale`. `equivalent` points at an
existing unit id; two equivalent rules inside one proposal are written as one
unit with several source references.

A conflict carries
`"resolution": {"status": "resolved" | "unresolved", "assumptions": "…", "conditions": "…", "consequences": "…", "basis": "…"}`.
Describe what each side assumes, when each applies and what the choice costs.
Use `resolved` only if the material itself settles it and say how in `basis`.
Otherwise `unresolved`. Do not delete a side and do not invent a compromise.

A difference in terminology is not a difference in substance, and a shared
name is not a shared concept. Read both passages before choosing a type.

## Safety commands

| Need | Command |
|---|---|
| Preview without writing | `plan …` or `apply … --dry-run` |
| Approve or reject single changes | `apply … --accept ids` / `--reject ids` |
| Undo an evolution | `rollback --library L --skill S --to N` (restores version N as a new version) |
| Compare versions | `diff --library L --skill S --from A [--to B]` |
| Evolution reports | `history --library L --skill S` |
| Re-read a source | `apply … --reprocess` (units the new reading no longer yields are retired) |
| Remove a source | `remove-source --library L --source <id> [--skill S] [--dry-run]` |
| Trace a rule | `explain --library L --skill S --unit <id>` |
| Routing skill | `coordinator --library L --name <slug>` |

- Adding a source whose fingerprint is already integrated changes nothing.
- After `remove-source`, units marked `needs-review` are syntheses that lost an
  input. Re-synthesise them from the remaining sources in a follow-up evolve.
- Text the user wrote in a generated file outside the `b2s` markers is never
  touched. A marked block the user edited is kept; the fresh render is written
  to `knowledge/proposed/` and listed in the report. Tell the user.
- A `locked` unit keeps its wording and status whatever a later source says.
