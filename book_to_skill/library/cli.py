"""Command line for the skill library: plan, apply, evolve safety, inspection.

Every command prints JSON on stdout. Exit status: 0 ok, 1 validation
findings, 2 bad input.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Sequence

from .checks import validate_library, write_coordinator
from .integrate import apply_plan, build_plan, candidates, explain, remove_source
from .model import LibraryError, as_list, is_slug
from .store import diff_states, load_skill, load_version, rebuild_registry, read_json, rollback, versions


def load_proposal(paths: Sequence[str]) -> tuple[dict[str, Any], Path]:
    """Merge proposal fragments (e.g. one per chapter of a large book) into one."""
    merged: dict[str, Any] = {}
    for raw in paths:
        part = json.loads(Path(raw).read_text(encoding="utf-8"))
        if not isinstance(part, dict):
            raise LibraryError(f"{raw}: a proposal must be a JSON object")
        for key in ("mode", "operation"):
            if key in part and merged.setdefault(key, part[key]) != part[key]:
                raise LibraryError(f"{raw}: '{key}' differs between proposal fragments")
        seen = {s.get("key") for s in merged.get("sources", [])}
        for key in ("sources", "skills", "units", "relationships", "decisions"):
            for item in as_list(part.get(key)):
                if key == "sources" and item.get("key") in seen:
                    continue
                merged.setdefault(key, []).append(item)
    return merged, Path(paths[0]).resolve().parent


def _ids(value: str | None) -> list[str] | None:
    return [v.strip() for v in value.split(",") if v.strip()] if value else None


def _span(value: str) -> tuple[int, int]:
    first, _, last = value.partition("-")
    return int(first), int(last or first)


def _slice(args: argparse.Namespace) -> Any:
    lines = Path(args.text).read_text(encoding="utf-8").splitlines()
    ranges = [r for r in as_list(read_json(Path(args.metadata), {}).get("chapter_ranges"))] if args.metadata else []
    if args.pages:
        first, last = _span(args.pages)
        pages = [p for src in read_json(Path(args.pages_json))["sources"] for p in src.get("pages", []) if first <= p["physical_page"] <= last]
        return {"pages": [first, last], "text": "\n\f\n".join(p["text"] for p in pages)}
    if args.lines:
        first, last = _span(args.lines)
        return {"lines": [first, last], "text": "\n".join(lines[first - 1 : last])}
    if args.chapters:
        wanted = sorted({n for part in args.chapters.split(",") for n in range(_span(part)[0], _span(part)[1] + 1)})
        skipped = {n for part in (args.exclude or "").split(",") if part for n in range(_span(part)[0], _span(part)[1] + 1)}
        out = []
        for number in wanted:
            if number in skipped or not 1 <= number <= len(ranges):
                continue
            entry = ranges[number - 1]
            out.append({"chapter": number, "title": entry["title"].lstrip("# ").strip(), "lines": [entry["start_line"], entry["end_line"]], "text": "\n".join(lines[entry["start_line"] - 1 : entry["end_line"]])})
        return out
    return [
        {"chapter": n, "title": r["title"].lstrip("# ").strip(), "lines": [r["start_line"], r["end_line"]], "words": sum(len(line.split()) for line in lines[r["start_line"] - 1 : r["end_line"]])}
        for n, r in enumerate(ranges, start=1)
    ]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="book-to-skill-library", description="Build and evolve a multi-source library of competency skills.")
    sub = parser.add_subparsers(dest="command", required=True)

    def add(name: str, text: str, library: bool = True) -> argparse.ArgumentParser:
        cmd = sub.add_parser(name, help=text)
        if library:
            cmd.add_argument("--library", required=True, help="Directory that holds the skills (e.g. ~/.agents/skills/my-library)")
        return cmd

    for name, text in (("plan", "Validate a proposal and show the changes it would make (never writes)"), ("apply", "Apply a proposal: create or evolve skills")):
        cmd = add(name, text)
        cmd.add_argument("--proposal", required=True, nargs="+", help="Proposal JSON; several fragments are merged")
        cmd.add_argument("--accept", help="Comma-separated change ids to apply; everything else is rejected")
        cmd.add_argument("--reject", help="Comma-separated change ids to leave out")
        cmd.add_argument("--reprocess", action="store_true", help="Re-read a source that is already integrated")
        cmd.add_argument("--allow-duplicate", action="store_true", help="Allow a new skill that resembles an existing one")
        cmd.add_argument("--allow-near-duplicates", action="store_true", help="Allow near-identical statements without a declared relationship")
        if name == "apply":
            cmd.add_argument("--dry-run", action="store_true", help="Same as 'plan'")
            cmd.add_argument("--overwrite-manual-edits", action="store_true", help="Replace managed blocks the user edited")

    cmd = add("candidates", "Shortlist existing units and skills each proposed unit may relate to")
    cmd.add_argument("--proposal", required=True, nargs="+")
    cmd.add_argument("--top", type=int, default=3)

    cmd = add("slice", "List chapters of an extraction, or print selected chapters, lines or pages", library=False)
    cmd.add_argument("--text", required=True, help="full_text.txt from the extractor")
    cmd.add_argument("--metadata", help="metadata.json from the extractor (chapter ranges)")
    cmd.add_argument("--chapters", help="e.g. 1,3-5")
    cmd.add_argument("--exclude", help="Chapters to leave out, e.g. 4")
    cmd.add_argument("--lines", help="e.g. 120-480")
    cmd.add_argument("--pages", help="Physical page range, e.g. 12-30 (needs --pages-json)")
    cmd.add_argument("--pages-json", help="pdf_pages.json from --pdf-page-sidecar")

    cmd = add("remove-source", "Withdraw a source and recompute what depended on it")
    cmd.add_argument("--source", required=True)
    cmd.add_argument("--skill")
    cmd.add_argument("--dry-run", action="store_true")

    cmd = add("rollback", "Restore an earlier version as a new version")
    cmd.add_argument("--skill", required=True)
    cmd.add_argument("--to", type=int, required=True)

    cmd = add("diff", "Compare two versions of a skill")
    cmd.add_argument("--skill", required=True)
    cmd.add_argument("--from", dest="older", type=int, required=True)
    cmd.add_argument("--to", type=int, help="Defaults to the current state")

    cmd = add("history", "List versions and their evolution reports")
    cmd.add_argument("--skill", required=True)

    cmd = add("explain", "Trace one knowledge unit back to its sources and forward to the instructions")
    cmd.add_argument("--skill", required=True)
    cmd.add_argument("--unit", required=True)

    cmd = add("validate", "Check ids, references, relationships and progressive-disclosure rules")
    cmd.add_argument("--skill")

    add("registry", "Rebuild and print library.json")
    cmd = add("coordinator", "Write a routing skill for the library")
    cmd.add_argument("--name", required=True)
    return parser


def run(args: argparse.Namespace) -> tuple[Any, int]:
    library = Path(args.library).expanduser() if getattr(args, "library", None) else None
    if getattr(args, "skill", None) and not is_slug(args.skill):
        raise LibraryError(f"'{args.skill}' is not a skill slug")
    if args.command in ("plan", "apply"):
        proposal, base = load_proposal(args.proposal)
        plan = build_plan(library, proposal, base, reprocess=args.reprocess, allow_duplicate=args.allow_duplicate, allow_near_duplicates=args.allow_near_duplicates)
        dry = args.command == "plan" or args.dry_run
        return apply_plan(library, plan, accept=_ids(args.accept), reject=_ids(args.reject), dry_run=dry, overwrite_manual=getattr(args, "overwrite_manual_edits", False)), 0
    if args.command == "candidates":
        return candidates(library, load_proposal(args.proposal)[0], args.top), 0
    if args.command == "slice":
        return _slice(args), 0
    if args.command == "remove-source":
        return remove_source(library, args.source, args.skill, args.dry_run), 0
    if args.command == "rollback":
        report = rollback(library / args.skill, args.to)
        rebuild_registry(library)
        return report, 0
    if args.command == "diff":
        newer = load_version(library / args.skill, args.to) if args.to else load_skill(library / args.skill)
        return {"skill": args.skill, "from": args.older, "to": args.to or "current", **diff_states(load_version(library / args.skill, args.older), newer)}, 0
    if args.command == "history":
        hdir = library / args.skill / "knowledge" / "history"
        return [read_json(hdir / f"v{v}" / "evolution-report.json", {"version": v}) for v in versions(library / args.skill)], 0
    if args.command == "explain":
        return explain(library, args.skill, args.unit), 0
    if args.command == "validate":
        result = validate_library(library, args.skill)
        return result, 1 if any(result.values()) else 0
    if args.command == "registry":
        return rebuild_registry(library), 0
    return {"written": str(write_coordinator(library, args.name))}, 0


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result, status = run(args)
    except LibraryError as exc:
        print(json.dumps({"errors": exc.problems}, indent=2, ensure_ascii=False), file=sys.stderr)
        return 2
    except (OSError, json.JSONDecodeError) as exc:
        print(json.dumps({"errors": [f"{type(exc).__name__}: {exc}"]}, indent=2), file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return status


if __name__ == "__main__":
    sys.exit(main())
