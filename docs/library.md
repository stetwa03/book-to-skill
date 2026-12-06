---
description: "Build a multi-source library of chapter and competency skills and evolve it with new books, papers and notes, with per-rule source provenance, versioning and rollback."
seo_title: "Skill Library & Evolve - Multi-source Competency Skills"
---

# Skill library & Evolve

The classic conversion turns one book into one skill. The skill library turns
books, papers, documentation and notes into a set of skills that represent
**competencies**, and lets you keep enriching them with new sources without
regenerating anything.

It has two independent choices:

| | `create` | `evolve` |
|---|---|---|
| **`book`** | one skill for a whole book or a coherent set of publications | enrich it from other sources; each author's view stays distinguishable |
| **`chapter`** | one skill per chosen chapter, section or page range | enrich it from related passages elsewhere, matched by topic |
| **`competency`** | one skill per professional competency, across chapters and books | route a new source into every competency it informs |

Ask your agent, for example:

```text
/book-to-skill ~/books/discovery.pdf   make competency skills in a library called "venture"
/book-to-skill ~/books/vpd.epub ~/books/jobs.pdf   evolve my "venture" library with these
```

## Who does what

| Agent (language model) | `book_to_skill/library/` (deterministic, stdlib only) |
|---|---|
| reads sources in slices | lists and cuts chapters, line and page ranges (`slice`) |
| identifies competencies, extracts atomic knowledge units | checks every unit, type, origin and target |
| decides how new and existing rules relate | shortlists lexically similar units (`candidates`); refuses unclassified restatements |
| writes a proposal JSON | verifies every quote, chapter and page against the extracted text |
| shows the preview, collects approval | plans changes with ids, applies accepted ones |
| re-synthesises units flagged `needs-review` | renders files, versions, snapshots, rolls back, removes sources |

The agent protocol is [`references/library-and-evolve.md`](https://github.com/virgiliojr94/book-to-skill/blob/master/references/library-and-evolve.md),
loaded only when this mode runs.

## What a library skill looks like

```
<library>/
├── library.json                 registry: skills, scopes, sources, versions,
│                                shared units, potential duplicates, dependencies
└── end-user-profile/
    ├── SKILL.md                 operating instructions only (small, always loaded)
    ├── CHANGELOG.md             one entry per version
    ├── references/              loaded on demand; a file exists only if it has content
    │   ├── principles.md  procedures.md  frameworks.md  decision-rules.md  examples.md
    │   ├── framework-comparison.md      agreements, complements, alternatives, superseded
    │   ├── conflicts.md                 contradictions, both sides kept
    │   └── source-index.md              every source and the units it supports
    └── knowledge/               read only for provenance questions
        ├── sources.json  knowledge-units.json  relationships.json  skill.json
        ├── manifest.json                hashes of generated blocks (manual-edit detection)
        ├── history/v1, v2, …            full snapshot + evolution-report.json per version
        └── proposed/                    fresh renders withheld from blocks you edited
```

`SKILL.md` states the competency, when to use it and when not, required inputs,
questions for the user, the procedure, decision rules and variants, expected
results, validation criteria, limits, related skills and the reference files.
Rules themselves stay in `references/`; instructions cite them by unit id.

## Data model

**Source** (`sources.json`): `id` (`src-<title>-<sha8>`), `title`, `authors`,
`year`, `edition`, `identifiers` (ISBN / DOI / URL), `type`, `location`,
`sha256`, `added_on`.

**Knowledge unit** (`knowledge-units.json`): `id` (`ku-…`, stable across
evolutions), `type`, `statement`, `origin`, `status`
(`active` · `superseded` · `retired` · `needs-review`), `sources[]`, `context`,
`derived_from[]`, `borrowed`, `locked`, `created_in`, `updated_in`, `history[]`.

**Source reference** inside a unit: `source`, `chapter`, `section`, `pages`,
`lines`, `anchor`, `locator_status` (`verified` or `unavailable`).

**Relationship** (`relationships.json`): `from`, `to`, `type`, `rationale`,
`selection_criteria`, `resolution`, `status`.

The provenance chain is traceable end to end with
`tools/skill_library.py explain --library L --skill S --unit ku-…`:
source → passage (anchor, lines, chapter, page) → unit → synthesis
(`derived_from` / `synthesised_into`) → the instruction lines that cite it,
plus the unit's history.

### Origins

| `origin` | Meaning |
|---|---|
| `source-derived` | stated by the source |
| `multi-source-synthesis` | the agent's merge of several sources; never shown as an author's framework |
| `ai-inference` | the agent's own conclusion, traced to the units it rests on |
| `user-defined` | a rule you added |
| `empirically-validated` | confirmed in practice, with evidence |

### Relationships

| `type` | Effect on stored knowledge |
|---|---|
| `equivalent` | one unit, several source references |
| `complementary`, `extends` | both kept and linked |
| `alternative`, `context-dependent` | both kept with selection criteria |
| `conflicting` | both kept; assumptions, conditions and consequences recorded; `resolved` or `unresolved` |
| `supersedes` | older unit marked superseded and kept in history |
| `unique` | new unit with no counterpart |

## What is checked, and what is not

Checked by code on every `plan` / `apply`:

- A quoted anchor must occur in the extracted source text.
- A chapter is derived from the extractor's chapter ranges; a contradicting
  one is rejected.
- Page numbers need `pdf_pages.json` evidence (`--pdf-page-sidecar`) showing
  the anchor on that page.
- A reference without a verifiable anchor is stored and displayed as
  "exact locator unavailable".
- An `ai-inference` or synthesis unit must name what it was derived from.
- During `evolve` every new unit must be classified against existing
  knowledge, and a near-identical statement cannot be declared `unique`.
- A new skill that resembles an existing one is refused unless you allow it.

Not checked by code: whether the agent's paraphrase is faithful to the passage,
and whether two rules really are equivalent or conflicting. Those are the
agent's semantic judgement. The anchor and line span are stored so that you or
another agent can check them.

## Safety

| You want to | Use |
|---|---|
| see changes before anything is written | `plan`, or `apply --dry-run` |
| take some changes and leave others | `apply --accept chg-…` / `--reject chg-…` |
| undo an evolution | `rollback --skill S --to N` (version N returns as a new version) |
| compare versions | `diff --skill S --from A --to B` |
| re-read a source | `apply --reprocess` |
| withdraw a source | `remove-source --source src-…` |

- Every version is snapshotted in `knowledge/history/`; nothing is overwritten
  for good, including by rollback.
- Adding a source that is already integrated (same file fingerprint) is a
  no-op.
- Removing a source retires units only it supported, restores rules it had
  superseded, deactivates their relationships and marks syntheses that lost an
  input as `needs-review`. Rewording those is left to the agent.
- Text you write outside the `<!-- b2s:begin … -->` markers is never touched.
  If you edit inside a marked block, the block is kept as you left it and the
  fresh render goes to `knowledge/proposed/`. Working-tree changes made since
  the last version are also snapshotted before any write.
- Mark a unit `"locked": true` to pin its wording and status.

## Command reference

```bash
python3 tools/skill_library.py <command> --library <dir> [...]
```

`plan` · `apply` · `candidates` · `slice` · `remove-source` · `rollback` ·
`diff` · `history` · `explain` · `validate` · `registry` · `coordinator`.
All commands print JSON. Exit status: `0` ok, `1` validation findings, `2` bad
input. Run any command with `--help` for its options.

## Limits

- The library tool does not call a model. Quality of competencies, units and
  relationship judgements depends on the agent that writes the proposal.
- The automated tests cover structure, provenance, integration rules,
  versioning and progressive-disclosure budgets on synthetic sources. They do
  not measure whether an agent performs a task better with a generated skill;
  that needs a live evaluation.
- Classic single-book skills (the `chapters/` layout) are not part of a
  library and are not converted automatically.
