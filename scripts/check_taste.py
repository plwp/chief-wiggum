#!/usr/bin/env python3
"""Run pinned Taste browser checkers on an explicit public-page inventory.

FAIL and failed/incomplete measurements block; WARN stays in the report.
See docs/taste-review.md for scope, prerequisites and the deliberate pin update.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

PIN = "9b4bf937a1f69348126959c15d2f99a73e65699b"
WIDTHS = [1440, 768, 390]
DEFAULT_VENDOR = Path.home() / ".chief-wiggum" / "vendor" / "taste-skill"


def validate_vendor(vendor: Path) -> Path:
    """Never update or execute a dirty/unpinned vendor checkout implicitly."""
    def git(*args):
        return subprocess.run(
            ["git", "-C", str(vendor), *args], capture_output=True, text=True,
            check=True, timeout=30,
        ).stdout.strip()

    if git("rev-parse", "HEAD") != PIN:
        raise ValueError(f"Taste clone must be pinned to {PIN}; see docs/taste-review.md")
    if git("status", "--porcelain", "--untracked-files=all"):
        raise ValueError("Taste clone has local changes; restore the reviewed pin before running")
    scripts = vendor / "skills" / "taste-skill" / "scripts"
    for checker in ("consistency", "perf"):
        if not (scripts / f"{checker}.mjs").is_file():
            raise ValueError(f"pinned Taste checker missing: {checker}.mjs")
    return scripts


def run_checker(cmd: list[str], *, timeout: int) -> subprocess.CompletedProcess:
    """Bound the whole checker process tree, including its private Chrome."""
    with subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        start_new_session=True,
    ) as proc:
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            stdout, stderr = proc.communicate()
            raise subprocess.TimeoutExpired(cmd, timeout, output=stdout, stderr=stderr) from None
        return subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)


def read_report(checker: str, report: Path) -> tuple[list[int], dict, list[str]]:
    """Validate coverage independently of exit status, keeping every finding."""
    data = json.loads(report.read_text())
    counts = {"FAIL": 0, "WARN": 0}
    details = []

    def finding(severity, description):
        if severity not in {"PASS", "WARN", "FAIL"}:
            raise ValueError(f"unknown verdict {severity!r}")
        if severity in counts:
            counts[severity] += 1
            details.append(f"{severity}: {description}")

    if checker == "consistency":
        measured = data["widths"]
        widths = [w["width"] for w in measured]
        if data.get("notCheckedAt") or any(w.get("failed") or w["screens"] <= 0 for w in measured):
            raise ValueError("consistency could not walk every width")
        for width in measured:
            for f in width["findings"]:
                finding(f["sev"], f'{width["width"]}px {f["check"]}: {f["msg"]}')
            for error in width.get("errors", []):
                details.append(f'WARN: {width["width"]}px probe error: {error}')
        for f in data.get("sweep", {}).get("findings", []):
            finding(f["sev"], f'sweep {f["check"]}: {f["msg"]}')
        for skipped in data.get("notChecked", []):
            details.append(f"WARN: not checked: {skipped}")
        if data["counts"] != counts:
            raise ValueError("consistency finding counts do not match report")
    else:
        if data["partial"]:
            raise ValueError("perf report is partial")
        measured = data["results"]
        widths = [w["w"] for w in measured]
        for width in measured:
            if not width["rows"]:
                raise ValueError("perf has no measurements")
            for row in width["rows"]:
                finding(row["verdict"], f'{width["w"]}px {row["name"]}: {row["value"]} {row.get("note", "")}')
    if sorted(widths) != sorted(WIDTHS):
        raise ValueError(f"incomplete widths: expected {WIDTHS}, measured {widths}")
    return widths, counts, details


def check_page(url: str, checker: str, scripts: Path, directory: Path, output: Path, timeout: int) -> dict:
    directory.mkdir(parents=True)
    report = directory / "report.json"
    cmd = ["node", str(scripts / f"{checker}.mjs"), url, "--profile", str(directory / "chrome")]
    if checker == "consistency":
        cmd += ["--widths", ",".join(map(str, WIDTHS)), "--out", str(directory)]
    else:
        cmd += ["--json", str(report)]
        for width in WIDTHS:
            cmd += ["--w", str(width)]
    result = {
        "checker": checker, "page": url, "command": cmd, "widths": [],
        "counts": {"FAIL": 0, "WARN": 0}, "details": [], "errors": [],
        "report": str(report.relative_to(output)),
        "stdout": str((directory / "stdout.log").relative_to(output)),
        "stderr": str((directory / "stderr.log").relative_to(output)),
    }
    stdout = stderr = ""
    try:
        proc = run_checker(cmd, timeout=timeout)
        stdout, stderr = proc.stdout, proc.stderr
        result["exit"] = proc.returncode
        if proc.returncode not in (0, 1):
            result["errors"].append(f"checker exited {proc.returncode}")
    except subprocess.TimeoutExpired as exc:
        def decode(value):
            return value.decode(errors="replace") if isinstance(value, bytes) else value or ""
        stdout, stderr = decode(exc.output), decode(exc.stderr)
        result["exit"] = None
        result["errors"].append(f"checker timed out after {timeout}s")
    except OSError as exc:
        result["exit"] = None
        result["errors"].append(str(exc))
    (directory / "stdout.log").write_text(stdout)
    (directory / "stderr.log").write_text(stderr)
    try:
        result["widths"], result["counts"], result["details"] = read_report(checker, report)
        if result["exit"] == 1 and not result["counts"]["FAIL"]:
            result["errors"].append("checker exited 1 without a FAIL finding")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        result["errors"].append(f"invalid or missing report: {exc}")
    return result


def write_summary(output: Path, summary: dict) -> None:
    (output / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    lines = [f'Taste review: {summary["outcome"].upper()}',
             f'{summary["counts"]["FAIL"]} FAIL, {summary["counts"]["WARN"]} WARN', ""]
    lines.extend(f"ERROR: {error}" for error in summary["errors"])
    for check in summary["checks"]:
        lines += [f'{check["checker"]}: {check["page"]}',
                  f'Report: [{check["report"]}]({check["report"]})',
                  *check["details"], *(f"ERROR: {error}" for error in check["errors"]), ""]
    text = "\n".join(lines) + "\n"
    (output / "summary.md").write_text(text)
    print(text, end="")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pages", required=True, type=Path, help="JSON array of public http(s) URLs; [] explicitly means none")
    parser.add_argument("--vendor-dir", type=Path, default=DEFAULT_VENDOR)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--timeout", type=int, default=900, help="seconds per checker per page")
    args = parser.parse_args(argv)
    output = args.output_dir.resolve()
    output.mkdir(parents=True, exist_ok=True)
    summary = {"pin": PIN, "outcome": "error", "pages": [], "checks": [],
               "counts": {"FAIL": 0, "WARN": 0}, "errors": []}
    try:
        pages = json.loads(args.pages.read_text())
        if not isinstance(pages, list) or any(not isinstance(p, str) for p in pages):
            raise ValueError("--pages must be a JSON array of public URLs")
        for page in pages:
            url = urlsplit(page)
            if url.scheme not in {"http", "https"} or not url.hostname or url.username or url.password:
                raise ValueError("pages must be http(s) URLs without credentials")
        if args.timeout <= 0:
            raise ValueError("--timeout must be positive")
        summary["pages"] = list(dict.fromkeys(pages))
        if not pages:
            summary["outcome"] = "inapplicable"
        else:
            scripts = validate_vendor(args.vendor_dir.resolve())
            # A fresh directory prevents an old report from satisfying a failed rerun.
            run_dir = Path(tempfile.mkdtemp(prefix="run-", dir=output))
            for index, url in enumerate(summary["pages"]):
                for checker in ("consistency", "perf"):
                    result = check_page(url, checker, scripts, run_dir / str(index) / checker, output, args.timeout)
                    summary["checks"].append(result)
                    for severity in summary["counts"]:
                        summary["counts"][severity] += result["counts"][severity]
            if any(c["errors"] for c in summary["checks"]):
                summary["outcome"] = "error"
            else:
                summary["outcome"] = "findings" if summary["counts"]["FAIL"] else "pass"
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        summary["errors"].append(str(exc))
    write_summary(output, summary)
    return int(summary["outcome"] in {"error", "findings"})


if __name__ == "__main__":
    raise SystemExit(main())
