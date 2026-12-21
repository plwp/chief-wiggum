#!/usr/bin/env python3
"""Initialize an epic ledger, render provisional briefs, or record supersession."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import artifacts
from chief_wiggum.assumptions import load_ledger, nonempty, render_brief
from env import slugify


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init", help="Create an empty ledger without replacing existing entries")
    init.add_argument("--repo", required=True)
    init.add_argument("--epic", required=True)
    brief = commands.add_parser("brief", help="Report assumptions; never blocks work")
    brief.add_argument("epic_dir", type=Path)
    supersede = commands.add_parser("supersede", help="Record an actual contradicting human/customer decision")
    supersede.add_argument("epic_dir", type=Path)
    supersede.add_argument("id")
    supersede.add_argument("--source", required=True)
    supersede.add_argument("--by", choices=["customer", "human"], required=True)
    supersede.add_argument("--decision", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "init":
            directory = artifacts.Resolver.resolve(args.repo).epic_dir(slugify(args.epic))
            directory.mkdir(parents=True, exist_ok=True)
            path = directory / "assumptions.json"
            try:
                with path.open("x") as stream:
                    stream.write('{"assumptions": []}\n')
            except FileExistsError:
                pass
            print(path)
            return 0
        entries, errors = load_ledger(args.epic_dir)
        path = args.epic_dir / "assumptions.json"
        if args.command == "brief":
            print(render_brief(entries, errors, present=path.exists()), end="")
            return 0
        if errors or not nonempty(args.source) or not nonempty(args.decision):
            raise ValueError("a valid ledger and a cited customer/human decision are required")
        entry = next((e for e in entries if e["id"].lower() == args.id.lower()), None)
        if entry is None:
            raise ValueError(f"unknown assumption: {args.id}")
        if entry["status"] == "superseded":
            raise ValueError("already superseded; retain the original decision history")
        entry["status"] = "superseded"
        entry["superseded_by"] = {"type": args.by, "source": args.source,
                                  "decision": args.decision,
                                  "at": datetime.now(timezone.utc).isoformat()}
        doc = json.loads(path.read_text())
        doc["assumptions"] = entries
        path.write_text(json.dumps(doc, indent=2) + "\n")
        return 0
    except (OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
