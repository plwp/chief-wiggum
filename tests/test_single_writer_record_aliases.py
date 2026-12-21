"""Keep record writes visible without reintroducing unrelated literal owners."""

import json
import subprocess
import sys
from pathlib import Path

import check_single_writer as sw
import pytest


@pytest.mark.parametrize("inv_id,field,source", [
    ("INV-fh-002", "consult.cost_usd", 'rec["cost_usd"] = 0.0\n'),
    ("INV-fh-002", "consult.cost_usd", 'c["cost_usd"] += amount\n'),
    ("INV-fh-002", "consult.cost_usd", 'consults.setdefault(key, {"cost_usd": 0.0})\n'),
    ("INV-fh-002", "consult.cost_usd", 'Consult(cost_usd=cost)\n'),
    ("INV-dag-001", "journal.graph_revision", 'state["graph_revision"] += 1\n'),
    ("INV-dag-001", "journal.graph_revision", 'candidate["graph_revision"] += 1\n'),
    ("INV-dag-001", "journal.graph_revision", 'def initial():\n    return {"graph_revision": 0}\n'),
], ids=["record", "augmented-record", "setdefault", "entity-keyword",
        "journal-state", "journal-candidate", "returned-state"])
def test_record_aliases_find_owner_and_block_second_writer(tmp_path, inv_id, field, source):
    epic = tmp_path / "epic"
    epic.mkdir()
    (epic / "invariants.md").write_text(
        f"<!-- @cw-writes {inv_id} controls_field={field} sanctioned_writers=owner.py -->\n"
    )
    src = tmp_path / "src"
    src.mkdir()
    (src / "owner.py").write_text(source)
    (src / "other.py").write_text(source)
    result = subprocess.run(
        [sys.executable, str(Path(sw.__file__)), str(epic), "--source", str(src),
         "--gate", "coverage", "--format", "json"],
        capture_output=True, text=True,
    )
    report = json.loads(result.stdout)
    assert result.returncode == 1, result.stdout + result.stderr
    assert report["blind"] == []
    assert {(w["file"], w["field"], w["sanctioned"]) for w in report["writers"]} == {
        ("owner.py", field, True), ("other.py", field, False),
    }
    assert [(w["file"], w["field"]) for w in report["violations"]] == [("other.py", field)]
