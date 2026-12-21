#!/usr/bin/env python3
"""Render ``config/languages.json`` into ``docs/languages.md`` (#162).

The declared language support matrix is authored once, as data
(``config/languages.json``); this script is the ONLY thing that turns it into
prose, so the doc can never silently drift from the artifact both
``check_deps.py`` and ``scripts/emitters/`` consume — the same
"mechanical, not trusted" discipline as ``scripts/extract_design.py`` for
design tokens.

CLI:
    python3 scripts/render_languages_doc.py            # write docs/languages.md
    python3 scripts/render_languages_doc.py --check    # verify it's up to date (CI gate)
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from chief_wiggum import languages as cw_languages  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUTPUT = REPO_ROOT / "docs" / "languages.md"


def render(path: Path | str = cw_languages.DEFAULT_PATH) -> str:
    """Render the full markdown doc from the matrix at ``path``."""
    langs = cw_languages.languages(path)
    generic = sorted(cw_languages.generic_tier_extensions(path))
    unsupported = sorted(cw_languages.unsupported_extensions(path))

    lines = [
        "# Language Support Matrix",
        "",
        "Generated from `config/languages.json` by `scripts/render_languages_doc.py` "
        "(#162) — do not hand-edit this file; edit the config and re-run the script "
        "(wired into `/update`).",
        "",
        "Consumed by `check_deps.py` (`--list-languages`, the `language-tier-1` "
        "dependency profile) and by `scripts/emitters/` (the per-language emitter "
        "fallback chain: language-specific emitter -> generic regex tier -> "
        "skip-with-warning). See `docs/single-writer.md` / `docs/traceability.md` "
        "for what the emitters feed.",
        "",
        "## Languages",
        "",
        "| Language | Tier | Status | Extensions | LSP | Emitters | Test parser | "
        "Extractor | func_regex |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for name, lang in langs.items():
        exts = ", ".join(f"`{e}`" for e in lang.extensions)
        lines.append(
            f"| {name} | {lang.tier} | {lang.status} | {exts} | {lang.lsp or '—'} | "
            f"{', '.join(lang.emitters) or '—'} | {lang.test_parser or '—'} | "
            f"{lang.extractor or '—'} | {'yes' if lang.func_regex else 'no'} |"
        )

    lines += [
        "",
        "## Generic regex tier",
        "",
        "Extensions with no dedicated per-language emitter module, scanned by the "
        "generic (language-agnostic) regex tier (`scripts/emitters/generic.py`) — "
        "the pre-#162 behavior of `check_single_writer.py` / `check_traceability.py`:",
        "",
        ", ".join(f"`{e}`" for e in generic) or "(none)",
    ]

    lines += [
        "",
        "## Recognized-but-unsupported extensions",
        "",
        "Encountering one of these during a full-repo scan is NEVER a silent skip — "
        "`check_single_writer.py` / `check_traceability.py` surface an explicit "
        "coverage warning (`unsupported_extension_counts`) in both `--gate` and "
        "plain (query) output:",
        "",
        ", ".join(f"`{e}`" for e in unsupported) or "(none)",
    ]

    # The shared tier remains unsupported after a clean-corpus rejection probe.
    # Keep the decision in the renderer so regeneration cannot resurrect the
    # superseded pending status (chief-wiggum#413).
    if ".lua" in unsupported:
        lines += [
            "",
            "### Tier decision: `.lua` (chief-wiggum#413)",
            "",
            "**Decision: retain recognized-but-unsupported.** The generic regex "
            "tier fails a clean Lua corpus; standalone `.lua` files continue to "
            "produce an explicit coverage warning, and a field whose only writer "
            "is in one remains `blind`. Inline Lua in a scanned host file keeps "
            "its existing Redis write detection (chief-wiggum#377).",
            "",
            "The external-link fixture coupling is already removed: those tests "
            "use the fictional `.cwnolang` extension. It is no longer a reason "
            "to hold Lua back. The measured emitter behavior is the reason.",
            "",
            "Evidence: `tests/fixtures/lua_tier_clean` contains four Lua files "
            "and one Go observer with no writes, plus three controlled fields. "
            "Each field has exactly one sanctioned write in `write/writer.lua`. "
            "The corpus is synthetic and clean by construction; it is a "
            "rejection probe, not validation on a shipped Lua application. "
            "[Reproduction and per-site results]"
            "(../tests/fixtures/lua_tier_clean/README.md).",
            "",
            "| Measurement | Current unsupported tier | Generic-tier candidate |",
            "|---|---|---|",
            "| Source files scanned | 1 | 5 |",
            "| Controlled fields | 3 | 3 |",
            "| Actual writers detected | 0 | 2 of 3 |",
            "| False violations on clean code | 0 | 4 |",
            "| Blind fields | 3 | 1 |",
            "| Outcome | blind | findings |",
            "",
            "The candidate treats code inside **long comments** (`--[[...]]`, "
            "`--[=[...]=]`) and **long strings** (`[[...]]`) as writes. "
            "It also counts `redis.call('HGET', ...)` as a writer through the "
            "generic mutation-context path, and misses "
            "`record[\"bracket_field\"] = ARGV[1]`. A lower blind count would "
            "therefore hide incomplete coverage while adding false blockers.",
            "",
            "Reconsider promotion after these lexical, read/write and literal "
            "assignment gaps are addressed, then measure a shipped Lua corpus "
            "and re-derive `check_single_writer`'s validation record with "
            "`gate_validation_designer.py revalidate check_single_writer` "
            "(see `docs/gate-rollout.md` and `docs/gate-validation.md`). "
            "This decision changes no scanned population or scanner behavior, "
            "so the existing validation record is unchanged.",
        ]

    # Two kinds of not-yet-tier-1 slot, rendered separately so "designed,
    # unbuilt" (nothing runs) is never confused with "tier 2" (it runs, it
    # measures, it just has no dedicated emitter/LSP behind it).
    partial = [
        lang for lang in langs.values()
        if lang.requires and not lang.built and "designed" not in lang.status
    ]
    designed = [
        lang for lang in langs.values()
        if lang.requires and not lang.built and "designed" in lang.status
    ]

    if partial:
        lines += [
            "",
            "## Partially supported (tier 2)",
            "",
            "These languages ARE scanned and measured — the quality/debt population, "
            "clone detection and the ratchet pass-set all see them — but no dedicated "
            "emitter module or LSP exists, so write-site/trace facts come from the "
            "generic regex tier. Listed here with exactly what is still missing for "
            "tier 1.",
            "",
        ]
        for lang in partial:
            lines += [
                f"### {lang.name.capitalize()}",
                "",
                f"Trigger: {lang.trigger}",
                "",
                "Missing for tier 1:",
                "",
            ]
            lines += [f"- {r}" for r in lang.requires]
            if lang.note:
                lines += ["", lang.note]
            lines.append("")

    if designed:
        lines += ["", "## Designed, unbuilt slots", ""]
        for lang in designed:
            lines += [
                f"### {lang.name.capitalize()}",
                "",
                f"Trigger: {lang.trigger}",
                "",
                "Requires when triggered:",
                "",
            ]
            lines += [f"- {r}" for r in lang.requires]
            if lang.note:
                lines += ["", lang.note]
            lines.append("")

    return "\n".join(lines).rstrip("\n") + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify the output file matches the freshly rendered doc; exit 1 if stale "
        "(no write). For a CI/pre-commit staleness gate.",
    )
    parser.add_argument(
        "--output",
        default=str(DEFAULT_OUTPUT),
        help=f"Output path (default: {DEFAULT_OUTPUT})",
    )
    parser.add_argument(
        "--config",
        default=str(cw_languages.DEFAULT_PATH),
        help="Path to languages.json (default: config/languages.json)",
    )
    args = parser.parse_args(argv)

    rendered = render(args.config)
    out_path = Path(args.output)

    if args.check:
        current = out_path.read_text() if out_path.exists() else None
        if current != rendered:
            print(
                f"Error: {out_path} is stale — run `python3 scripts/render_languages_doc.py` "
                "to refresh it",
                file=sys.stderr,
            )
            return 1
        print(f"{out_path} is up to date.")
        return 0

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(rendered)
    print(f"Wrote {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
