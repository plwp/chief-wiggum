#!/usr/bin/env python3
"""
Scan epic architecture artifacts for unresolved external unknowns.

The marker convention: any artifact string (JSON model field or markdown prose)
containing an UPPERCASE `TBD`, `UNRESOLVED`, or `PLACEHOLDER` token marks a fact
that could not be confirmed against a real source (schema names, config values,
external endpoints, metric definitions, ...). Authors write e.g.

    "expression": "orders.total_cents > 0  -- TBD: confirm column against dbt model"
    "UNRESOLVED: which Cloudflare account hosts the prod stream?"

Unknowns must gate dependent work, not silently propagate into implementation.
/architect runs this after synthesis and reports open unknowns as blockers;
/implement-wave runs it before each wave and gates tickets whose artifacts
carry markers.

JSON markers use the nearest ticket-bearing provenance (a field or operation
can override its entity's owners). Root provenance describes the whole model;
it applies to root strings, not unowned nested objects. Unattributed markers
remain findings and keep the scan nonzero, without inventing blocked tickets.

CLI:
    python3 scripts/check_unresolved.py <epic-dir-or-file> [...] [--format text|json]

Exit codes: 0 = no unresolved markers (or nothing to scan), 1 = markers found
OR the scanner could not read an artifact that exists, 2 = usage error.

This gate blocks by DEFAULT (there is no `--gate` flag): a workflow runs it to
decide whether dependent work may proceed, so a marker is blocking wherever it
is run. Outcome vocabulary is #289's standard four states —
``pass | findings | inapplicable | error`` — where ``error`` means an artifact
was present and the scanner could not see it, which is never a pass.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

# Uppercase-only, whole-word: lowercase "tbd"/"placeholder" in normal prose
# (e.g. an input field's placeholder text) must not trip the gate.
#
# UNVERIFIED is matched only in MARKER POSITION -- introducing a claim
# ("UNVERIFIED: the live webhook secret", "UNVERIFIED whether ...") -- never as
# a bare word, because it is also legitimate domain vocabulary (a `FactStatus`
# enum member, a state-machine state). Measured over 314 shipped epic artifacts
# in 9 repos: a bare-word alias fired 22 times, 18 of them on that enum (82%
# false); the marker-position form fired 4 times, all 4 genuine author-written
# unknowns that this gate had been silently ignoring (chief-wiggum#350).
MARKER_RE = re.compile(
    r"\b(?:TBD|UNRESOLVED|PLACEHOLDER)\b"
    r"|\bUNVERIFIED\b(?=\s*[:\-\u2014]"
    r"|\s+(?:whether|if|that|which|what|how|why|who|when|where)\b)"
)

SCANNED_SUFFIXES = {".json", ".md"}
TICKET_REF_RE = re.compile(
    r"(?P<ticket>#?\d+|(?:gh:)?[\w.-]+/[\w.-]+#\d+|local:docs/issues/\d+\.md)"
    r"(?:\s+AC-\d+)?$"
)


@dataclass
class Finding:
    file: str
    location: str  # JSON path or "line N"
    marker: str
    text: str
    tickets: list[str]  # tickets this finding blocks (from derived_from provenance)


@dataclass
class ScanReport:
    """Findings PLUS what was actually measured (#289).

    ``unparsed`` names artifacts that exist and could not be read or parsed.
    Before #289 those were a stderr warning and an empty finding list — the
    marker-bearing file the scanner never opened looked exactly like a clean
    one, and factory telemetry recorded it as a pass.
    """

    findings: list[Finding]
    unparsed: list[dict]
    files_scanned: int

    @property
    def applicability(self) -> str:
        if self.unparsed:
            return "error"
        if not self.files_scanned:
            return "inapplicable"
        return "applicable"

    @property
    def outcome(self) -> str:
        """The standard four-state gate outcome (#289): pass | findings |
        inapplicable | error. Derived, never stored."""
        if self.unparsed:
            return "error"
        if not self.files_scanned:
            return "inapplicable"
        return "findings" if self.findings else "pass"

    @property
    def measured(self) -> dict:
        return {"files_scanned": self.files_scanned, "files_unparsed": len(self.unparsed)}


def _ticket_ref(ref: str) -> str | None:
    """Strip an AC suffix for gating; a bare AC id does not identify a ticket."""
    match = TICKET_REF_RE.fullmatch(ref.strip())
    return match.group("ticket") if match else None


def _provenance_tickets(ancestors: list, root=None, provenance_entry=None) -> list[str]:
    """Use the closest ticket provenance, retaining AC refs for the report.

    Model-level provenance must not claim otherwise unowned nested objects.
    A marker directly on the root still uses that root's provenance.
    """
    scoped = ancestors[1:] if len(ancestors) > 1 and ancestors[0] is root else ancestors
    for node in reversed(scoped):
        if not isinstance(node, dict):
            continue
        tickets: list[str] = []
        # The marker may itself be in a provenance entry's description.
        provenance = [node] if node is provenance_entry else node.get("derived_from", []) or []
        for prov in provenance:
            if isinstance(prov, dict) and prov.get("type") in ("ticket", "acceptance_criterion"):
                ref = str(prov.get("ref", ""))
                # Explicit ticket refs must reach inventory validation, even
                # when malformed. Only AC provenance needs a ticket prefix;
                # a bare AC id inherits ownership from its enclosing object.
                if (prov.get("type") == "ticket" or _ticket_ref(ref)) and ref not in tickets:
                    tickets.append(ref)
        if tickets:
            return tickets
    return []


def scan_json(path: Path, unparsed: list[dict] | None = None) -> list[Finding]:
    try:
        data = json.loads(path.read_text())
    except (json.JSONDecodeError, OSError) as exc:
        print(f"WARNING: cannot parse {path}: {exc}", file=sys.stderr)
        if unparsed is not None:
            # #289: structural, not just a stderr line. An artifact the scanner
            # could not read is a BROKEN INSTRUMENT — its markers, if any, are
            # unknown, and "no markers found" would be a lie about it.
            unparsed.append({"file": str(path), "reason": f"{type(exc).__name__}: {exc}"})
        return []

    findings: list[Finding] = []

    def walk(node, json_path: str, ancestors: list, provenance_entry=None) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                # Ratchet case IDs contain literal parametrized inputs, which
                # may themselves exercise this scanner's marker vocabulary.
                # Exempt only the generated top-level case lists; notes and
                # architecture fields (even in a scorecard) still gate work.
                if (path.name == "ratchet-scorecard.json" and not json_path
                        and key in {"pass_set", "test_files_unresolved"}
                        and isinstance(value, list)
                        and all(isinstance(item, str) for item in value)):
                    continue
                if key == "derived_from" and isinstance(value, list):
                    for i, entry in enumerate(value):
                        walk(entry, f"{json_path}.{key}[{i}]", ancestors + [node], entry)
                else:
                    walk(value, f"{json_path}.{key}", ancestors + [node], provenance_entry)
        elif isinstance(node, list):
            for i, item in enumerate(node):
                walk(item, f"{json_path}[{i}]", ancestors, provenance_entry)
        elif isinstance(node, str):
            match = MARKER_RE.search(node)
            if match:
                findings.append(Finding(
                    file=str(path),
                    location=json_path.lstrip("."),
                    marker=match.group(0),
                    text=node.strip()[:200],
                    tickets=_provenance_tickets(ancestors, data, provenance_entry),
                ))

    walk(data, "", [])
    return findings


def scan_markdown(path: Path, unparsed: list[dict] | None = None) -> list[Finding]:
    findings: list[Finding] = []
    try:
        lines = path.read_text().splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        print(f"WARNING: cannot read {path}: {exc}", file=sys.stderr)
        if unparsed is not None:
            unparsed.append({"file": str(path), "reason": f"{type(exc).__name__}: {exc}"})
        return []
    for lineno, line in enumerate(lines, start=1):
        match = MARKER_RE.search(line)
        if match:
            ticket_refs = re.findall(r"#\d+", line)
            findings.append(Finding(
                file=str(path),
                location=f"line {lineno}",
                marker=match.group(0),
                text=line.strip()[:200],
                tickets=ticket_refs,
            ))
    return findings


def collect_files(targets: list[Path]) -> list[Path]:
    files: list[Path] = []
    for target in targets:
        if target.is_dir():
            files.extend(sorted(p for p in target.rglob("*") if p.suffix in SCANNED_SUFFIXES))
        elif target.suffix in SCANNED_SUFFIXES:
            files.append(target)
    return files


def scan(targets: list[Path]) -> list[Finding]:
    """Backward-compatible entry point: just the findings. Callers that need
    to know whether the scan actually MEASURED anything use ``scan_report``."""
    return scan_report(targets).findings


def scan_report(targets: list[Path]) -> ScanReport:
    findings: list[Finding] = []
    unparsed: list[dict] = []
    scanned = 0
    for path in collect_files(targets):
        before = len(unparsed)
        if path.suffix == ".json":
            findings.extend(scan_json(path, unparsed))
        else:
            findings.extend(scan_markdown(path, unparsed))
        if len(unparsed) == before:
            scanned += 1
    return ScanReport(findings=findings, unparsed=unparsed, files_scanned=scanned)


def blocked_tickets(findings: list[Finding]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for f in findings:
        # One unknown blocks a ticket once, even if several ACs cite it.
        # Retain unknown ticket refs so inventory can fail closed on them.
        for ticket in dict.fromkeys(_ticket_ref(ref) or ref for ref in f.tickets):
            counts[ticket] = counts.get(ticket, 0) + 1
    return counts


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Scan epic artifacts for unresolved external unknowns (TBD/UNRESOLVED/PLACEHOLDER markers)"
    )
    parser.add_argument("targets", nargs="+", help="Epic directory or artifact file(s) to scan")
    parser.add_argument("--format", choices=["text", "json"], default="text")
    args = parser.parse_args()

    targets = [Path(t) for t in args.targets]
    missing = [t for t in targets if not t.exists()]
    if missing:
        for t in missing:
            print(f"ERROR: {t} does not exist", file=sys.stderr)
        return 2

    report = scan_report(targets)
    findings = report.findings
    blocked = blocked_tickets(findings)

    if args.format == "json":
        print(json.dumps({
            "findings": [asdict(f) for f in findings],
            "blocked_tickets": blocked,
            "unattributed": [asdict(f) for f in findings if not f.tickets],
            "count": len(findings),
            # #289: the outcome and its denominator travel with the findings,
            # so a zero count is never ambiguous about WHY it is zero.
            "applicability": report.applicability,
            "outcome": report.outcome,
            "measured": report.measured,
            "unparsed": report.unparsed,
        }, indent=2))
    else:
        print(f"Measured: {report.files_scanned} file(s) scanned"
              + (f", {len(report.unparsed)} unreadable" if report.unparsed else ""))
        if report.unparsed:
            print("\nERROR: artifact(s) present that the scanner could NOT read — "
                  "their markers are unknown, so this is not a clean result "
                  "(chief-wiggum#289):\n")
            for u in report.unparsed:
                print(f"  {u['file']}: {u['reason']}")
            print("")
        if report.outcome == "inapplicable":
            print("INAPPLICABLE: no .json/.md artifact to scan under the given target(s); "
                  "nothing was checked (not a real pass)")
        elif not findings:
            print("OK: no unresolved markers found")
        else:
            print(f"UNRESOLVED: {len(findings)} marker(s) found\n")
            for f in findings:
                tickets = f" [blocks {', '.join(f.tickets)}]" if f.tickets else " [unattributed]"
                print(f"  {f.file} ({f.location}){tickets}")
                print(f"    {f.marker}: {f.text}")
            if blocked:
                print("\nTickets blocked by unresolved unknowns:")
                for ticket, count in sorted(blocked.items()):
                    print(f"  {ticket}: {count} unresolved marker(s)")

    try:  # factory telemetry; no-op unless enabled, never breaks the gate
        import os
        _here = os.path.dirname(os.path.abspath(__file__))
        if _here not in sys.path:
            sys.path.insert(0, _here)
        from factory_log import emit_gate
        repo = os.path.basename(os.path.abspath(str(targets[0]))) if targets else None
        # #289: a run that could not read its inputs is NOT logged as a pass —
        # that mislabelling is how a broken instrument entered the telemetry
        # record as evidence of health.
        emit_gate("check_unresolved",
                  "fail" if (findings or report.unparsed) else "pass",
                  caught=len(findings), repo=repo)
    except Exception:
        pass

    # An artifact the scanner could not read exits non-zero for the same
    # reason a marker does: dependent work must not proceed on it.
    return 1 if (findings or report.unparsed) else 0


if __name__ == "__main__":
    sys.exit(main())
