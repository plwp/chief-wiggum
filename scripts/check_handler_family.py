#!/usr/bin/env python3
"""Report HTTP handlers missing a protection present in every sibling (#378).

Go net/http signatures only. Families default to package directory + receiver;
--family DIRECTORY_GLOB explicitly groups sibling packages instead. Every other
handler must have the signal (even in a two-handler family); counts are evidence,
not a confidence score. Checks direct bodies for named semaphore operations,
client-IP derivation calls, and blacklist calls, ignoring comments and strings.

These are lexical signals, NOT proof of a non-blocking semaphore, fail-closed
derivation, execution order, or coverage on every path. Helpers, middleware,
aliases, other frameworks/languages and custom protection names are not resolved.
All HTTP handlers are compared: health/public routes can legitimately differ.
Review each finding. Precision is measured in use before any promotion; there is
deliberately no blocking flag. All report outcomes exit 0; CLI usage errors exit 2.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import re
from collections import defaultdict
from pathlib import Path

from check_perf import _load_go, _parse_funcs

_SEM_NAME = r"\b[\w.]*(?:sem|semaphore|concurrency|slots)[\w.]*"
SIGNALS = {
    "semaphore": re.compile(
        rf"{_SEM_NAME}\s*<-|<-\s*{_SEM_NAME}|"
        rf"{_SEM_NAME}\s*\.\s*(?:TryAcquire|Acquire)\s*\(", re.I),
    "client-ip": re.compile(
        r"\bclientip\s*\.\s*Derive\s*\(|"
        r"\b(?:deriveClientIP|clientIP|realIP)\s*\(", re.I),
    "blacklist": re.compile(
        r"\b[\w.]*blacklist[\w.]*\s*(?:\.\s*\w+\s*)?\(", re.I),
}


def scan(source: Path, family_globs: tuple[str, ...] = ()) -> dict:
    """Return a deterministic report with denominators and per-finding siblings."""
    report = {
        "outcome": "inapplicable", "reason": "no comparable Go HTTP handler families",
        "mode": "report-only", "findings": [], "unreadable": [],
        "measured": {"files_scanned": 0, "handlers": 0, "families_compared": 0,
                     "handlers_compared": 0},
    }
    if not source.is_dir():
        report.update(outcome="error", reason="source is not an existing directory")
        return report
    files, unreadable = _load_go(source)
    handlers = [fn for fn in _parse_funcs(files) if fn.is_handler]
    report["unreadable"] = unreadable
    report["measured"].update(files_scanned=len(files), handlers=len(handlers))
    families = defaultdict(list)
    for fn in handlers:
        directory = Path(fn.file.rel).parent.as_posix()
        matches = [pattern for pattern in family_globs if fnmatch.fnmatchcase(directory, pattern)]
        if len(matches) > 1:
            report.update(outcome="error", reason=f"overlapping --family globs for {directory}")
            return report
        if family_globs and not matches:
            continue
        key = matches[0] if matches else f"{directory}:{fn.recv or '(functions)'}"
        body = fn.file.code[fn.body_start:fn.body_end + 1]
        protections = {name for name, pattern in SIGNALS.items() if pattern.search(body)}
        families[key].append((fn, protections))
    for family, members in sorted(families.items()):
        if len(members) < 2:
            continue
        report["measured"]["families_compared"] += 1
        report["measured"]["handlers_compared"] += len(members)
        for fn, protections in members:
            siblings = [(other, guards) for other, guards in members if other is not fn]
            shared = set.intersection(*(guards for _, guards in siblings))
            for protection in sorted(shared - protections):
                report["findings"].append({
                    "file": fn.file.rel, "line": fn.decl_line, "handler": fn.label,
                    "family": family, "protection": protection,
                    "sibling_count": len(siblings),
                    "siblings": [{"file": other.file.rel, "line": other.decl_line,
                                  "handler": other.label} for other, _ in siblings],
                })
    report["findings"].sort(key=lambda f: (f["file"], f["line"], f["protection"]))
    if unreadable:
        report.update(outcome="error", reason="source files could not be read; comparison is incomplete")
    elif report["measured"]["families_compared"]:
        report.update(outcome="findings" if report["findings"] else "pass", reason="")
    return report


def render_text(report: dict) -> str:
    measured = report["measured"]
    lines = [f"OUTCOME: {report['outcome']} — handler-family (report-only)",
             f"Measured: {measured['files_scanned']} Go files, {measured['handlers']} handlers, "
             f"{measured['families_compared']} families / {measured['handlers_compared']} handlers compared"]
    if report["reason"]:
        lines.append(report["reason"])
    for finding in report["findings"]:
        lines.append(f"{finding['file']}:{finding['line']}: {finding['handler']} missing "
                     f"{finding['protection']} signal shared by {finding['sibling_count']} siblings "
                     f"(family {finding['family']})")
        lines.extend(f"  sibling: {s['file']}:{s['line']} {s['handler']}" for s in finding["siblings"])
    lines.extend(f"Unreadable: {item['file']}: {item['reason']}" for item in report["unreadable"])
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source", type=Path, required=True, help="Target repository source root")
    parser.add_argument("--family", action="append", default=[], metavar="DIRECTORY_GLOB",
                        help="Group matching source-relative directories; repeat for separate families. "
                             "Unmatched handlers are excluded; overlapping groups are an error.")
    parser.add_argument("--json", action="store_true", help="Emit a structured report")
    args = parser.parse_args(argv)
    report = scan(args.source, tuple(args.family))
    print(json.dumps(report, indent=2) if args.json else render_text(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
