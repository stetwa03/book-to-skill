"""Tests for the multi-source skill library (book_to_skill/library).

Sources are small synthetic documents in tests/fixtures/library that contain,
on purpose, an equivalent, a complementary, a conflicting, an alternative and a
superseding rule. No model is called: the agent's semantic output is a
proposal dict built here, and the tests check what the deterministic core does
with it.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from book_to_skill.library import LibraryError, apply_plan, build_plan, candidates, explain, remove_source  # noqa: E402
from book_to_skill.library.checks import SKILL_MD_MAX_LINES, validate_library, write_coordinator  # noqa: E402
from book_to_skill.library.cli import main as cli_main  # noqa: E402
from book_to_skill.library.store import load_skill, read_json, rollback, versions  # noqa: E402

FIXTURES = ROOT_DIR / "tests" / "fixtures" / "library"
MODES = ("book", "chapter", "competency")

# Per mode: which skill receives the profile / value / segmentation knowledge.
SLUGS = {
    "book": {"profile": "field-guide", "value": "field-guide", "segment": "field-guide"},
    "chapter": {"profile": "profile-chapter", "value": "value-chapter", "segment": "segmentation-chapter"},
    "competency": {"profile": "end-user-profile", "value": "value-proposition", "segment": "market-segmentation"},
}
TOPICS = {
    "profile": ("End user profile", "Defining who the end user is", "Chapter 2 End User Profile"),
    "value": ("Value proposition", "Stating what the customer gains", "Chapter 3 Value Proposition"),
    "segment": ("Market segmentation", "Splitting a market and choosing a beachhead", "Chapter 1 Market Segmentation"),
}


@pytest.fixture(scope="module")
def extraction(tmp_path_factory):
    """Run the real extractor on the first source: text plus chapter ranges."""
    workdir = tmp_path_factory.mktemp("extract")
    subprocess.run(
        [sys.executable, str(ROOT_DIR / "scripts" / "extract.py"), str(FIXTURES / "field-guide.md"), "--mode", "text", "--install-missing", "no"],
        check=True, capture_output=True, env={**os.environ, "BOOK_SKILL_WORKDIR": str(workdir)},
    )
    return workdir


def source_a(extraction):
    return {
        "key": "A", "title": "Customer Discovery Field Guide", "authors": ["Ada North"], "year": 2019, "type": "book",
        "identifiers": {"isbn": "000-0-00-000000-0"}, "path": str(FIXTURES / "field-guide.md"),
        "text_path": str(extraction / "full_text.txt"), "metadata_path": str(extraction / "metadata.json"),
    }


SOURCE_B = {"key": "B", "title": "The Jobs Handbook", "authors": ["Ben Ortiz"], "year": 2021, "type": "book", "path": str(FIXTURES / "jobs-handbook.md")}
SOURCE_C = {"key": "C", "title": "Customer Discovery Field Guide", "authors": ["Ada North"], "year": 2024, "edition": "2nd", "type": "book", "path": str(FIXTURES / "field-guide-2e.md")}


def skill_entry(mode, topic, units, **extra):
    title, competency, chapter = TOPICS[topic]
    slug = SLUGS[mode][topic]
    if mode == "book":
        title, competency = "Customer Discovery Field Guide", "Applying the field guide end to end"
    entry = {
        "slug": slug, "title": title, "competency": competency,
        "description": f"{competency}. Use when the task is about {title.lower()}.",
        "activation": [f"The user asks for help with {title.lower()}"],
        "not_for": ["Pricing or go-to-market work"],
        "inputs": ["A description of the product and its market"],
        "questions": ["Who have you already talked to?"],
        "procedure": [{"text": "Apply the core rules", "units": units}, "Write up the result"],
        "outputs": ["A one-page written result"],
        "validation": ["Every claim traces to an interview or a number"],
        "pitfalls": ["Writing from assumptions"],
    }
    if mode == "chapter":
        entry["scope"] = {"source": "A", "chapters": [chapter]}
    entry.update(extra)
    return entry


def unit(key, skill, statement, source, quote, type_="principle", **extra):
    refs = [{"source": source, "quote": quote}] if source else []
    return {"key": key, "skills": [skill], "type": type_, "statement": statement, "origin": "source-derived", "sources": refs, **extra}


def create_proposal(mode, extraction):
    s = SLUGS[mode]
    topics = ["profile"] if mode == "book" else ["profile", "value", "segment"]
    by_skill = {"profile": ["a-demo", "a-ten"], "value": ["a-number"], "segment": ["a-seg"]}
    if mode == "book":
        skills = [skill_entry(mode, "profile", ["a-demo", "a-ten", "a-number", "a-seg"])]
    else:
        skills = [skill_entry(mode, t, by_skill[t]) for t in topics]
    return {
        "mode": mode, "operation": "create", "sources": [source_a(extraction)], "skills": skills,
        "units": [
            unit("a-seg", s["segment"], "Split the market into segments whose members share the same pain and buy in the same way.", "A", "segments whose members share the same pain"),
            unit("a-beach", s["segment"], "Pick one beachhead segment before selling anywhere else.", "A", "Pick one beachhead segment"),
            unit("a-demo", s["profile"], "Describe the end user by demographics first: age, income, job title and location.", "A", "Describe the end user by demographics first"),
            unit("a-ten", s["profile"], "Interview at least ten end users before writing the profile.", "A", "Interview at least ten end users", type_="technique"),
            unit("a-guess", s["profile"], "A profile built without interviews is a guess.", "A", None),
            unit("a-number", s["value"], "State the value proposition as a number the customer already tracks.", "A", "a number the customer already tracks"),
            unit("a-compare", s["value"], "Compare the customer's state before and after using the product.", "A", "before and after using the product", type_="technique"),
        ],
    }


def uid(library, slug, fragment):
    for u in load_skill(library / slug)["units"].values():
        if fragment in u["statement"]:
            return u["id"]
    raise AssertionError(f"no unit containing {fragment!r} in {slug}")


def evolve_proposal(mode, library):
    s = SLUGS[mode]
    ten, demo, number = uid(library, s["profile"], "ten end users"), uid(library, s["profile"], "demographics first"), uid(library, s["value"], "a number the customer")
    return {
        "mode": mode, "operation": "evolve", "sources": [SOURCE_B],
        "units": [
            unit("b-ten", s["profile"], "Talk to no fewer than ten end users before drafting the profile.", "B", "no fewer than ten end users", type_="technique"),
            unit("b-circ", s["profile"], "Describe the end user by the circumstance in which the need arises, not by demographics.", "B", "by the circumstance in which the need arises"),
            unit("b-struggle", s["profile"], "Record the moment of struggle that made the user look for a solution.", "B", "the moment of struggle", type_="technique"),
            unit("b-progress", s["value"], "Express value as progress on the job the customer is trying to get done.", "B", "progress on the job the customer is trying to get done"),
            {"key": "syn", "skills": [s["profile"]], "type": "procedure-step", "origin": "multi-source-synthesis", "derived_from": [ten, "b-struggle"],
             "statement": "Run the interviews first and capture each user's moment of struggle while doing so."},
        ],
        "relationships": [
            {"from": "b-ten", "to": ten, "type": "equivalent"},
            {"from": "b-circ", "to": demo, "type": "conflicting", "rationale": "The sources start the profile from opposite ends.",
             "resolution": {"status": "unresolved", "assumptions": "North assumes buyers cluster by demographics; Ortiz assumes need arises from circumstance.",
                            "conditions": "Demographics suit mass consumer targeting; circumstance suits new-category products.",
                            "consequences": "The choice decides who gets recruited for interviews."}},
            {"from": "b-struggle", "to": ten, "type": "complementary", "rationale": "Says what to capture during the interviews the other rule demands."},
            {"from": "b-progress", "to": number, "type": "alternative", "rationale": "Two ways to express the same gain.",
             "selection_criteria": "Use the number when the customer tracks a metric; use progress when the gain is qualitative."},
            {"from": "syn", "to": ten, "type": "extends", "rationale": "Combines the interview rule with what to record."},
        ],
        "decisions": ["Kept both ways of describing the end user; the material does not settle the dispute."],
    }


def run(library, proposal, **kwargs):
    apply_kwargs = {k: kwargs.pop(k) for k in ("accept", "reject", "dry_run", "overwrite_manual") if k in kwargs}
    return apply_plan(library, build_plan(library, proposal, ROOT_DIR, **kwargs), **apply_kwargs)


@pytest.fixture
def library(tmp_path):
    return tmp_path / "lib"


def built(library, extraction, mode="competency", evolve=True):
    run(library, create_proposal(mode, extraction))
    if evolve:
        run(library, evolve_proposal(mode, library))
    return SLUGS[mode]


# --- the six mode x operation combinations ---------------------------------


@pytest.mark.parametrize("mode", MODES)
def test_create_then_evolve_in_every_mode(library, extraction, mode):
    report = run(library, create_proposal(mode, extraction))
    expected = set(SLUGS[mode].values())
    assert set(report["skills"]) == expected
    assert all(versions(library / slug) == [1] for slug in expected)
    assert validate_library(library) == {slug: [] for slug in expected}

    report = run(library, evolve_proposal(mode, library))
    touched = {SLUGS[mode]["profile"], SLUGS[mode]["value"]}
    assert set(report["skills"]) == touched
    assert all(versions(library / slug) == [1, 2] for slug in touched)
    assert validate_library(library) == {slug: [] for slug in expected}
    assert all(r["operation"] == f"{mode}+evolve" for r in report["skills"].values())


def test_book_mode_holds_one_skill_and_evolve_cannot_add_one(library, extraction):
    two = create_proposal("book", extraction)
    two["skills"].append(skill_entry("competency", "value", []))
    with pytest.raises(LibraryError, match="exactly one skill"):
        build_plan(library, two, ROOT_DIR)
    run(library, create_proposal("book", extraction))
    extra = {"mode": "book", "operation": "evolve", "skills": [skill_entry("competency", "value", [], justification="x")]}
    with pytest.raises(LibraryError, match="does not add skills"):
        build_plan(library, extra, ROOT_DIR)


def test_chapter_mode_checks_scope_and_marks_borrowed_context(library, extraction):
    proposal = create_proposal("chapter", extraction)
    stray = unit("a-stray", SLUGS["chapter"]["profile"], "Pick the beachhead before profiling its end user.", "A", "Pick one beachhead segment")
    proposal["units"].append(stray)
    with pytest.raises(LibraryError, match="outside the skill's scope"):
        build_plan(library, proposal, ROOT_DIR)
    stray["borrowed"] = True
    run(library, proposal)
    text = (library / "profile-chapter" / "references" / "principles.md").read_text()
    assert "context borrowed from outside this skill's scope" in text
    assert "Chapter 1 Market Segmentation" in text  # origin of the borrowed context is shown
    missing = create_proposal("chapter", extraction)
    del missing["skills"][0]["scope"]
    with pytest.raises(LibraryError, match="chapter mode needs 'scope'"):
        build_plan(library / "other", missing, ROOT_DIR)


def test_competency_evolve_needs_justification_for_a_new_skill(library, extraction):
    built(library, extraction, evolve=False)
    new = skill_entry("competency", "segment", [])
    new.update(slug="experiment-design", title="Experiment design", competency="Designing tests of a risky assumption")
    proposal = {"mode": "competency", "operation": "evolve", "skills": [new]}
    with pytest.raises(LibraryError, match="needs a 'justification'"):
        build_plan(library, proposal, ROOT_DIR)
    new["justification"] = "No existing skill covers testing assumptions."
    assert "experiment-design" in run(library, proposal)["skills"]


def test_duplicate_skill_is_refused(library, extraction):
    built(library, extraction, evolve=False)
    clone = skill_entry("competency", "profile", [], justification="again")
    clone["slug"] = "end-user-profiling"
    proposal = {"mode": "competency", "operation": "evolve", "skills": [clone]}
    with pytest.raises(LibraryError, match="duplicate of 'end-user-profile'"):
        build_plan(library, proposal, ROOT_DIR)
    assert build_plan(library, proposal, ROOT_DIR, allow_duplicate=True)["new_skills"]


# --- Agent Skills structure and progressive disclosure ---------------------


def test_generated_skill_is_a_valid_agent_skill(library, extraction):
    s = built(library, extraction)
    skill = library / s["profile"]
    result = subprocess.run([sys.executable, str(ROOT_DIR / "tools" / "validate_skill.py"), str(skill / "SKILL.md")], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (skill / "SKILL.md").read_text().startswith(f"---\nname: {s['profile']}\ndescription: ")
    present = {p.relative_to(skill).as_posix() for p in skill.rglob("*") if p.is_file() and "history" not in p.parts}
    assert {"SKILL.md", "CHANGELOG.md", "references/principles.md", "references/procedures.md", "references/conflicts.md",
            "references/framework-comparison.md", "references/source-index.md", "knowledge/sources.json",
            "knowledge/knowledge-units.json", "knowledge/relationships.json"} <= present
    # No empty or pointless files: this skill has no framework or example units.
    assert "references/frameworks.md" not in present and "references/examples.md" not in present
    assert not (library / s["segment"] / "knowledge" / "relationships.json").exists()


def test_progressive_disclosure_keeps_knowledge_out_of_skill_md(library, extraction):
    s = built(library, extraction)
    skill = library / s["profile"]
    entry = (skill / "SKILL.md").read_text()
    state = load_skill(skill)
    assert len(entry.splitlines()) <= SKILL_MD_MAX_LINES
    assert not any(u["statement"] in entry for u in state["units"].values())  # rules live in references/
    assert not any(src["sha256"] in entry or sid in entry for sid, src in state["sources"].items())
    on_demand = sum(len(p.read_text()) for p in (skill / "references").glob("*.md")) + sum(len(p.read_text()) for p in (skill / "knowledge").glob("*.json"))
    assert len(entry) < on_demand / 3  # the always-loaded part is the small part
    for path in (skill / "references").glob("*.md"):
        assert f"`references/{path.name}`" in entry


# --- provenance ------------------------------------------------------------


def test_locators_are_verified_against_the_source(library, extraction):
    s = built(library, extraction, evolve=False)
    state = load_skill(library / s["profile"])
    ten = state["units"][uid(library, s["profile"], "ten end users")]["sources"][0]
    assert ten["locator_status"] == "verified" and ten["chapter"] == "Chapter 2 End User Profile"
    assert ten["lines"][0] == ten["lines"][1] and ten["pages"] is None
    guess = state["units"][uid(library, s["profile"], "is a guess")]["sources"][0]
    assert guess["locator_status"] == "unavailable" and guess["anchor"] is None
    assert "exact locator unavailable" in (library / s["profile"] / "references" / "principles.md").read_text()
    source = next(iter(state["sources"].values()))
    assert {"id", "title", "authors", "year", "edition", "identifiers", "type", "location", "sha256", "added_on"} <= set(source)
    assert len(source["sha256"]) == 64 and source["identifiers"] == {"isbn": "000-0-00-000000-0"}


@pytest.mark.parametrize("change, message", [
    ({"quote": "Interview at least fifty end users"}, "quote not found in source text"),
    ({"quote": "Interview at least ten end users", "pages": [12]}, "no page evidence"),
    ({"pages": [12]}, "without a quote"),
    ({"quote": "Interview at least ten end users", "chapter": "Chapter 3 Value Proposition"}, "not the declared"),
    ({"source": "Z"}, "unknown source"),
])
def test_invented_references_are_rejected(library, extraction, change, message):
    proposal = create_proposal("competency", extraction)
    ref = {"source": "A", **change}
    proposal["units"].append({"key": "bad", "skills": ["end-user-profile"], "type": "principle", "statement": "Something new entirely.", "origin": "source-derived", "sources": [ref]})
    with pytest.raises(LibraryError, match=message):
        build_plan(library, proposal, ROOT_DIR)


def test_page_numbers_need_page_evidence(library, extraction, tmp_path):
    sidecar = tmp_path / "pdf_pages.json"
    sidecar.write_text(json.dumps({"sources": [{"status": "ok", "pages": [
        {"physical_page": 7, "text": "Interview at least ten end users before you write the profile."}, {"physical_page": 8, "text": "Other."}]}]}))
    proposal = create_proposal("competency", extraction)
    proposal["sources"][0]["pages_path"] = str(sidecar)
    ten = next(u for u in proposal["units"] if u["key"] == "a-ten")
    ten["sources"][0]["pages"] = [8]
    with pytest.raises(LibraryError, match="not on declared page"):
        build_plan(library, proposal, ROOT_DIR)
    ten["sources"][0]["pages"] = [7]
    run(library, proposal)
    assert load_skill(library / "end-user-profile")["units"][uid(library, "end-user-profile", "ten end users")]["sources"][0]["pages"] == [7]


def test_origin_rules_keep_ai_work_apart_from_the_authors(library, extraction):
    proposal = create_proposal("competency", extraction)
    guess = {"key": "inf", "skills": ["end-user-profile"], "type": "heuristic", "statement": "Stop interviewing once three interviews in a row add nothing.", "origin": "ai-inference"}
    proposal["units"].append(guess)
    with pytest.raises(LibraryError, match="must name the units it was inferred from"):
        build_plan(library, proposal, ROOT_DIR)
    guess["derived_from"] = ["a-ten"]
    proposal["units"].append({"key": "mine", "skills": ["end-user-profile"], "type": "constraint", "statement": "Never interview our own employees.", "origin": "user-defined", "locked": True})
    run(library, proposal)
    text = (library / "end-user-profile" / "references" / "principles.md").read_text()
    assert "AI inference, not stated in a source" in text and "user-defined" in text
    proposal["units"] = [{"key": "s", "skills": ["end-user-profile"], "type": "principle", "statement": "X is so.", "origin": "multi-source-synthesis", "sources": [{"source": "A"}]}]
    with pytest.raises(LibraryError, match="needs two sources or two 'derived_from'"):
        build_plan(library / "x", proposal, ROOT_DIR)


def test_explain_traces_source_to_instruction_and_back(library, extraction):
    s = built(library, extraction)
    ten = uid(library, s["profile"], "ten end users")
    answer = explain(library, s["profile"], ten)
    # Where does the rule come from?
    assert {src["title"] for src in answer["sources"]} == {"Customer Discovery Field Guide", "The Jobs Handbook"}
    assert all(src["locator_status"] == "verified" for src in answer["sources"])
    # Author's own method or AI synthesis?
    assert answer["unit"]["origin"] == "source-derived" and answer["is_original_author_method"] is False
    synthesis = explain(library, s["profile"], answer["synthesised_into"][0])
    assert synthesis["unit"]["origin"] == "multi-source-synthesis" and len(synthesis["derived_from"]) == 2
    # Which frameworks agree, which differ, and why choose one?
    assert {r["type"] for r in answer["relationships"]} == {"complementary", "extends"}
    alt = explain(library, s["value"], uid(library, s["value"], "progress on the job"))["relationships"][0]
    assert alt["type"] == "alternative" and "qualitative" in alt["selection_criteria"]
    # Which instruction uses it, and how did it change?
    assert answer["used_in_instructions"] == ["procedure: Apply the core rules"]
    assert [h["event"] for h in answer["history"]] == ["created", "sources-added"]
    assert [h["version"] for h in answer["history"]] == [1, 2]


# --- integration of several frameworks -------------------------------------


def test_equivalent_rules_become_one_unit_with_two_sources(library, extraction):
    s = built(library, extraction, evolve=False)
    before = load_skill(library / s["profile"])
    ten = uid(library, s["profile"], "ten end users")
    run(library, evolve_proposal("competency", library))
    after = load_skill(library / s["profile"])
    assert not any("no fewer than ten" in u["statement"] for u in after["units"].values())
    assert len({r["source"] for r in after["units"][ten]["sources"]}) == 2
    assert after["units"][ten]["statement"] == before["units"][ten]["statement"]  # identity and wording kept
    comparison = (library / s["profile"] / "references" / "framework-comparison.md").read_text()
    assert "Where the sources agree" in comparison and "North (2019)" in comparison and "Ortiz (2021)" in comparison


def test_unclassified_restatement_is_caught(library, extraction):
    built(library, extraction, evolve=False)
    proposal = {"mode": "competency", "operation": "evolve", "sources": [SOURCE_B], "units": [
        unit("b-ten", "end-user-profile", "Interview at least ten end users before writing the user profile.", "B", "no fewer than ten end users")]}
    with pytest.raises(LibraryError, match="must classify every new unit"):
        build_plan(library, proposal, ROOT_DIR)
    proposal["relationships"] = [{"from": "b-ten", "type": "unique"}]
    with pytest.raises(LibraryError, match="near-identical to"):
        build_plan(library, proposal, ROOT_DIR)
    hits = candidates(library, proposal)[0]
    assert hits["similar_units"][0]["unit"] == uid(library, "end-user-profile", "ten end users")
    assert hits["likely_skills"][0]["skill"] == "end-user-profile"


def test_conflict_keeps_both_rules_and_is_marked_unresolved(library, extraction):
    s = built(library, extraction)
    state = load_skill(library / s["profile"])
    assert all(state["units"][uid(library, s["profile"], f)]["status"] == "active" for f in ("demographics first", "by the circumstance"))
    conflicts = (library / s["profile"] / "references" / "conflicts.md").read_text()
    assert "UNRESOLVED" in conflicts and "demographics first" in conflicts and "by the circumstance" in conflicts
    assert "do not invent a compromise" in conflicts
    assert "1 unresolved conflict(s)" in (library / s["profile"] / "SKILL.md").read_text()
    assert read_json(library / "library.json")["skills"][s["profile"]]["unresolved_conflicts"] == 1


@pytest.mark.parametrize("rel_type, drop, message", [
    ("conflicting", "resolution", "conflict needs resolution.status"),
    ("alternative", "selection_criteria", "needs 'selection_criteria'"),
    ("complementary", "rationale", "needs a 'rationale'"),
])
def test_relationships_must_carry_their_reasoning(library, extraction, rel_type, drop, message):
    built(library, extraction, evolve=False)
    proposal = evolve_proposal("competency", library)
    next(r for r in proposal["relationships"] if r["type"] == rel_type).pop(drop)
    with pytest.raises(LibraryError, match=message):
        build_plan(library, proposal, ROOT_DIR)


def test_alternative_frameworks_stay_separate_with_selection_criteria(library, extraction):
    s = built(library, extraction)
    state = load_skill(library / s["value"])
    assert sum(1 for u in state["units"].values() if u["status"] == "active") == 3
    comparison = (library / s["value"] / "references" / "framework-comparison.md").read_text()
    assert "Alternative approaches and when to choose each" in comparison
    assert "Choose by: Use the number when the customer tracks a metric" in comparison


def test_new_edition_supersedes_without_deleting(library, extraction):
    s = built(library, extraction)
    ten = uid(library, s["profile"], "ten end users")
    run(library, {"mode": "competency", "operation": "evolve", "sources": [SOURCE_C],
                  "units": [unit("c-twenty", s["profile"], "Interview at least twenty end users before writing the profile.", "C", "Interview at least twenty end users", type_="technique")],
                  "relationships": [{"from": "c-twenty", "to": ten, "type": "supersedes", "rationale": "Second edition raises the minimum."}]})
    state = load_skill(library / s["profile"])
    assert state["units"][ten]["status"] == "superseded" and state["units"][ten]["history"][-1]["event"] == "superseded"
    assert "ten end users" not in (library / s["profile"] / "references" / "procedures.md").read_text()
    assert "Superseded rules" in (library / s["profile"] / "references" / "framework-comparison.md").read_text()
    # A step that cited the old rule loses that citation, and the report says so.
    assert ten not in json.dumps(state["meta"]["spec"])
    assert any("lost support" in d for d in read_json(library / s["profile"] / "knowledge" / "history" / "v3" / "evolution-report.json")["decisions"])
    # Removing the new edition brings the old rule back.
    remove_source(library, next(i for i, src in state["sources"].items() if src["edition"] == "2nd"))
    assert load_skill(library / s["profile"])["units"][ten]["status"] == "active"


# --- evolve safety ---------------------------------------------------------


def test_one_publication_updates_several_skills_and_leaves_the_rest(library, extraction):
    s = built(library, extraction, evolve=False)
    report = run(library, evolve_proposal("competency", library))
    assert set(report["skills"]) == {s["profile"], s["value"]}
    assert load_skill(library / s["segment"])["meta"]["version"] == 1
    registry = read_json(library / "library.json")
    jobs = next(src for src in registry["sources"].values() if src["title"] == "The Jobs Handbook")
    assert sorted(jobs["skills"]) == sorted([s["profile"], s["value"]])
    assert registry["skills"][s["profile"]]["version"] == 2


def test_a_unit_can_be_shared_between_skills(library, extraction):
    s = built(library, extraction, evolve=False)
    ten = uid(library, s["profile"], "ten end users")
    run(library, {"mode": "competency", "operation": "evolve", "sources": [SOURCE_B],
                  "units": [{**unit("b-ten", s["profile"], "Talk to no fewer than ten end users.", "B", "no fewer than ten end users"), "skills": [s["profile"], s["segment"]]}],
                  "relationships": [{"from": "b-ten", "to": ten, "type": "equivalent"}]})
    assert read_json(library / "library.json")["shared_units"] == {ten: [s["profile"], s["segment"]]}
    assert validate_library(library)[s["segment"]] == []


def test_adding_the_same_source_again_changes_nothing(library, extraction):
    s = built(library, extraction)
    units_before = (library / s["profile"] / "knowledge" / "knowledge-units.json").read_text()
    again = run(library, evolve_proposal("competency", library))
    assert again["no_op"] and len(again["skipped"]) >= 4
    # A second reading words the rules differently; the source fingerprint still stops it.
    reworded = evolve_proposal("competency", library)
    for u in reworded["units"]:
        u["statement"] = "Reworded: " + u["statement"]
    assert run(library, reworded)["no_op"]
    assert (library / s["profile"] / "knowledge" / "knowledge-units.json").read_text() == units_before
    assert versions(library / s["profile"]) == [1, 2]
    with pytest.raises(LibraryError, match="already exists; use operation 'evolve'"):
        build_plan(library, create_proposal("competency", extraction), ROOT_DIR)


def test_reprocess_rereads_a_source_and_retires_what_is_gone(library, extraction):
    s = built(library, extraction)
    proposal = evolve_proposal("competency", library)
    proposal["units"] = [u for u in proposal["units"] if u["key"] in ("b-ten", "b-circ")]
    proposal["relationships"] = [r for r in proposal["relationships"] if r["from"] in ("b-ten", "b-circ")]
    report = run(library, proposal, reprocess=True)
    withdrawn = [w["summary"] for w in report["skills"][s["profile"]]["units_withdrawn"]]
    assert len(withdrawn) == 1 and "moment of struggle" in withdrawn[0]
    assert load_skill(library / s["profile"])["units"][uid(library, s["profile"], "by the circumstance")]["status"] == "active"


def test_dry_run_and_selective_approval(library, extraction):
    s = built(library, extraction, evolve=False)
    proposal = evolve_proposal("competency", library)
    preview = run(library, proposal, dry_run=True)
    assert preview["dry_run"] and set(preview["skills"]) == {s["profile"], s["value"]}
    assert versions(library / s["profile"]) == [1] and not (library / s["profile"] / "references" / "conflicts.md").exists()
    conflict_unit = next(c["id"] for c in preview["changes"] if c["kind"] == "add-unit" and "circumstance" in c["summary"])
    report = run(library, proposal, reject=[conflict_unit])
    profile = report["skills"][s["profile"]]
    # The relationship that needed the rejected unit falls with it.
    assert len(profile["changes_rejected"]) == 2 and profile["conflicts_unresolved"] == []
    assert not any("circumstance" in u["statement"] for u in load_skill(library / s["profile"])["units"].values())
    only = next(c["id"] for c in preview["changes"] if c["kind"] == "add-unit" and "progress" in c["summary"])
    lib2 = library.parent / "lib2"
    built(lib2, extraction, evolve=False)
    assert set(run(lib2, evolve_proposal("competency", lib2), accept=[only])["skills"]) == {s["value"]}
    with pytest.raises(LibraryError, match="unknown change id"):
        run(lib2, evolve_proposal("competency", lib2), accept=["chg-999"])


def test_manual_edits_survive_an_evolve(library, extraction):
    s = built(library, extraction, evolve=False)
    skill_md = library / s["profile"] / "SKILL.md"
    text = skill_md.read_text()
    assert "- Writing from assumptions" in text
    text = text.replace("- Writing from assumptions", "- Writing from assumptions\n- MY RULE: check with legal first")
    skill_md.write_text(text + "\n## My own notes\n\nKeep this paragraph.\n")
    report = run(library, evolve_proposal("competency", library))
    after = skill_md.read_text()
    assert "MY RULE: check with legal first" in after and "Keep this paragraph." in after
    assert "Version 2" in after  # untouched blocks still update
    kept = report["skills"][s["profile"]]["manual_edits_preserved"]
    assert kept == ["SKILL.md [limits]"]
    proposed = library / s["profile"] / "knowledge" / "proposed" / "v2" / "SKILL.md__limits.md"
    assert "unresolved conflict" in proposed.read_text()
    assert (library / s["profile"] / "knowledge" / "history" / "v1-manual-1" / "SKILL.md").read_text().endswith("Keep this paragraph.\n")
    assert "Kept manual edit: SKILL.md [limits]" in (library / s["profile"] / "CHANGELOG.md").read_text()


def test_locked_unit_keeps_its_wording(library, extraction):
    s = built(library, extraction, evolve=False)
    ten = uid(library, s["profile"], "ten end users")
    path = library / s["profile"] / "knowledge" / "knowledge-units.json"
    data = read_json(path)
    next(u for u in data["units"] if u["id"] == ten)["locked"] = True
    path.write_text(json.dumps(data))
    proposal = evolve_proposal("competency", library)
    proposal["relationships"][0]["merged_statement"] = "Interview ten or more end users."
    report = run(library, proposal)
    unit_now = load_skill(library / s["profile"])["units"][ten]
    assert unit_now["statement"].startswith("Interview at least ten") and len(unit_now["sources"]) == 2
    assert any("is locked" in d for d in report["skills"][s["profile"]]["decisions"])


def test_merged_statement_is_marked_as_synthesis_and_keeps_the_original(library, extraction):
    s = built(library, extraction, evolve=False)
    ten = uid(library, s["profile"], "ten end users")
    proposal = evolve_proposal("competency", library)
    proposal["relationships"][0]["merged_statement"] = "Interview ten or more end users before writing or drafting the profile."
    run(library, proposal)
    unit_now = load_skill(library / s["profile"])["units"][ten]
    assert unit_now["origin"] == "multi-source-synthesis"
    revised = next(h for h in unit_now["history"] if h["event"] == "statement-revised")
    assert revised["previous"].startswith("Interview at least ten") and revised["previous_origin"] == "source-derived"


def test_history_reports_and_version_comparison(library, extraction, capsys):
    s = built(library, extraction)
    report = read_json(library / s["profile"] / "knowledge" / "history" / "v2" / "evolution-report.json")
    assert len(report["units_added"]) == 3 and report["sources_added"] == ["The Jobs Handbook"]
    assert [c["summary"] for c in report["units_changed"]][0].startswith("sources added: src-the-jobs-handbook-")
    assert len(report["conflicts_unresolved"]) == 1 and report["units_withdrawn"] == []
    assert any("opposite ends" in d for d in report["decisions"]) and any("does not settle" in d for d in report["decisions"])
    changelog = (library / s["profile"] / "CHANGELOG.md").read_text()
    assert "## v1 (" in changelog and "## v2 (" in changelog and "New source: The Jobs Handbook" in changelog
    v1 = load_skill(library / s["profile"] / "knowledge" / "history" / "v1")
    assert len(v1["units"]) == 3 and len(v1["sources"]) == 1  # the old version is intact
    assert cli_main(["diff", "--library", str(library), "--skill", s["profile"], "--from", "1"]) == 0
    assert len(json.loads(capsys.readouterr().out)["units_added"]) == 3
    assert cli_main(["history", "--library", str(library), "--skill", s["profile"]]) == 0
    assert [r["version"] for r in json.loads(capsys.readouterr().out)] == [1, 2]


def test_rollback_restores_an_earlier_version_as_a_new_one(library, extraction):
    s = built(library, extraction)
    skill = library / s["profile"]
    v1_units = (skill / "knowledge" / "history" / "v1" / "knowledge" / "knowledge-units.json").read_text()
    report = rollback(skill, 1)
    assert report["version"] == 3 and len(report["units_withdrawn"]) == 0 and versions(skill) == [1, 2, 3]
    state = load_skill(skill)
    assert json.loads(v1_units)["units"] == list(state["units"].values())
    assert len(state["sources"]) == 1 and not (skill / "references" / "conflicts.md").exists()
    assert len(load_skill(skill / "knowledge" / "history" / "v2")["units"]) == 6  # nothing was lost
    changelog = (skill / "CHANGELOG.md").read_text()
    assert "## v2 (" in changelog and "rollback to v1" in changelog
    assert validate_library(library)[s["profile"]] == []
    # The rolled-back source can be integrated again.
    assert not run(library, evolve_proposal("competency", library))["no_op"]
    with pytest.raises(LibraryError, match="has no version v9"):
        rollback(skill, 9)


def test_removing_a_source_recomputes_what_depended_on_it(library, extraction):
    s = built(library, extraction)
    skill = library / s["profile"]
    state = load_skill(skill)
    jobs = next(i for i, src in state["sources"].items() if src["title"] == "The Jobs Handbook")
    preview = remove_source(library, jobs, dry_run=True)
    assert set(preview["skills"]) == {s["profile"], s["value"]} and versions(skill) == [1, 2]
    remove_source(library, jobs)
    after = load_skill(skill)
    assert after["units"][uid(library, s["profile"], "demographics first")]["status"] == "active"
    assert after["units"][uid(library, s["profile"], "by the circumstance")]["status"] == "retired"
    assert after["units"][uid(library, s["profile"], "moment of struggle that")]["status"] == "retired"
    ten = after["units"][uid(library, s["profile"], "ten end users")]
    assert ten["status"] == "active" and [r["source"] for r in ten["sources"]] == [next(iter(after["sources"]))]
    synthesis = after["units"][uid(library, s["profile"], "Run the interviews first")]
    assert synthesis["status"] == "needs-review"  # lost one of its two inputs: the agent must re-synthesise
    assert "NEEDS REVIEW" in (skill / "references" / "procedures.md").read_text()
    assert jobs not in after["sources"] and not (skill / "references" / "conflicts.md").exists()
    assert all(r["status"] == "inactive" for r in after["relationships"] if r["type"] in ("conflicting", "complementary"))
    assert validate_library(library) == {slug: [] for slug in set(s.values())}
    assert versions(skill) == [1, 2, 3] and len(load_skill(skill / "knowledge" / "history" / "v2")["sources"]) == 2
    with pytest.raises(LibraryError, match="is not used by"):
        remove_source(library, jobs)


# --- library, coordinator, CLI ---------------------------------------------


def test_registry_describes_the_library(library, extraction):
    s = built(library, extraction)
    registry = read_json(library / "library.json")
    assert set(registry["skills"]) == set(s.values())
    entry = registry["skills"][s["profile"]]
    assert entry["competency"] == "Defining who the end user is" and entry["active_units"] == 6 and len(entry["sources"]) == 2
    assert registry["potential_duplicates"] == [] and registry["shared_units"] == {}


def test_coordinator_routes_without_holding_knowledge(library, extraction):
    s = built(library, extraction)
    path = write_coordinator(library, "discovery-coordinator")
    text = path.read_text()
    assert all(f"`{slug}`" in text for slug in s.values()) and "Use when:" in text
    assert set(read_json(library / "library.json")["skills"]) == set(s.values())  # not a knowledge skill
    with pytest.raises(LibraryError, match="choose another coordinator name"):
        write_coordinator(library, s["profile"])


def test_cli_plan_apply_validate_and_slice(library, extraction, tmp_path, capsys):
    whole = create_proposal("competency", extraction)
    first, second = tmp_path / "part1.json", tmp_path / "part2.json"
    # A large book is processed in fragments; the CLI merges them.
    first.write_text(json.dumps({**whole, "units": whole["units"][:4]}))
    second.write_text(json.dumps({"mode": "competency", "operation": "create", "sources": whole["sources"], "units": whole["units"][4:]}))
    args = ["--library", str(library), "--proposal", str(first), str(second)]
    assert cli_main(["plan", *args]) == 0
    assert json.loads(capsys.readouterr().out)["dry_run"] is True and not library.exists()
    assert cli_main(["apply", *args]) == 0
    assert len(json.loads(capsys.readouterr().out)["skills"]) == 3
    assert cli_main(["validate", "--library", str(library)]) == 0
    capsys.readouterr()
    (library / "end-user-profile" / "references" / "principles.md").unlink()
    assert cli_main(["validate", "--library", str(library)]) == 1
    assert "points to missing references/principles.md" in capsys.readouterr().out
    assert cli_main(["apply", *args]) == 2
    assert "already exists" in capsys.readouterr().err

    meta, text = str(extraction / "metadata.json"), str(extraction / "full_text.txt")
    assert cli_main(["slice", "--text", text, "--metadata", meta]) == 0
    assert [c["title"] for c in json.loads(capsys.readouterr().out)] == [t[2] for t in (TOPICS["segment"], TOPICS["profile"], TOPICS["value"])]
    assert cli_main(["slice", "--text", text, "--metadata", meta, "--chapters", "1-3", "--exclude", "2"]) == 0
    chapters = json.loads(capsys.readouterr().out)
    assert [c["chapter"] for c in chapters] == [1, 3] and "beachhead" in chapters[0]["text"] and "demographics" not in chapters[0]["text"]
