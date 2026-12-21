"""Entity-qualified Python writes, including the four cases from #452."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import check_single_writer as sw
import code_query
import pytest


def _gate(tmp_path, source, fields=("coupling.confidence", "consult.cost_usd")):
    epic = tmp_path / "epic"
    epic.mkdir()
    (epic / "invariants.md").write_text("\n".join(
        f"<!-- @cw-writes INV-owner-{i:03d} controls_field={field} "
        "sanctioned_writers=owner.py -->"
        for i, field in enumerate(fields, 1)
    ))
    src = tmp_path / "src"
    src.mkdir()
    (src / "owner.py").write_text(
        'coupling = {"confidence": 0.9}\nconsult = {"cost_usd": 1.0}\n'
    )
    (src / "other.py").write_text(source)
    result = subprocess.run(
        [sys.executable, str(Path(sw.__file__)), str(epic), "--source", str(src),
         "--gate", "coverage", "--format", "json"],
        capture_output=True, text=True,
    )
    return result, json.loads(result.stdout)


@pytest.mark.parametrize("source", [
    'findings.append({"confidence": int(item.confidence)})\n',
    'verdict = {"verdict": "hold", "confidence": 0.5}\n',
    "prompt = '{\"verdict\": \"go|kill|hold|recycle\", \"confidence\": 0.0,'\n",
    'layers = {name: {"cost_usd": 0.0} for name in ("orchestrator", "subagents", "consults")}\n',
], ids=["dead-code-finding", "kill-review-verdict", "prompt-string", "layer-accumulator"])
def test_four_reported_false_positives_clear(tmp_path, source):
    result, report = _gate(tmp_path, source)
    assert result.returncode == 0, result.stdout + result.stderr
    assert report["violations"] == []
    assert {w["field"] for w in report["writers"]} == {
        "coupling.confidence", "consult.cost_usd",
    }
    assert report["blind"] == []


@pytest.mark.parametrize("source,field", [
    ('other.confidence = 0.1\ncoupling.confidence = 0.2\n', "coupling.confidence"),
    ('other = {"confidence": 0.1}\ncoupling = {"confidence": 0.2}\n', "coupling.confidence"),
    ('other.append({"confidence": 0.1})\ncoupling.append({"confidence": 0.2})\n', "coupling.confidence"),
    ('data = {\n "other": {"confidence": 0.1},\n "coupling": {"confidence": 0.2}\n}\n', "coupling.confidence"),
    ('other = {"cost_usd": 0.1}\nconsult = {"cost_usd": 0.2}\n', "consult.cost_usd"),
], ids=["attribute", "dict", "append", "nested-dict", "consult-cost"])
def test_only_declared_entity_blocks_gate(tmp_path, source, field):
    result, report = _gate(tmp_path, source)
    assert result.returncode == 1, result.stdout + result.stderr
    assert [(w["file"], w["field"]) for w in report["violations"]] == [("other.py", field)]
    assert "coupling" in report["violations"][0]["text"] or field == "consult.cost_usd"


@pytest.mark.parametrize("source", [
    'prompt = "coupling.confidence = 1"\n',
    "prompt = '''\ncoupling.confidence = 1\n{\"confidence\": 1}\n'''\n",
    'prompt = r\'coupling["confidence"] = 1\'\n',
    'prompt = f"coupling.confidence = {value}"\n',
    '# coupling.confidence = 1\nvalue = coupling.confidence\n',
], ids=["quoted-assignment", "multiline", "raw", "f-string-text", "comment-and-read"])
def test_literal_text_and_reads_are_not_writes(tmp_path, source):
    result, report = _gate(tmp_path, source)
    assert result.returncode == 0, result.stdout + result.stderr
    assert report["violations"] == []


def test_same_leaf_on_two_declared_entities_is_claimed_independently(tmp_path):
    result, report = _gate(
        tmp_path, 'consult.cost_usd = 1\n', ("layer.cost_usd", "consult.cost_usd"),
    )
    assert result.returncode == 1
    assert [w["field"] for w in report["violations"]] == ["consult.cost_usd"]


def test_invalid_python_is_reported_unscanned_without_losing_other_writers(tmp_path):
    result, report = _gate(tmp_path, 'def unfinished(\n')
    assert result.returncode == 0, result.stdout + result.stderr
    assert [item["file"] for item in report["unscanned"]] == ["other.py"]
    assert "Python syntax" in report["unscanned"][0]["reason"]
    assert len(report["writers"]) == 2


@pytest.mark.parametrize("source", [
    'cursor.execute("UPDATE coupling SET confidence = ?", (value,))\n',
    'coupling.update({"confidence": value})\n',
    'coupling = dict(confidence=value)\n',
], ids=["sql-sink", "dict-update", "dict-constructor"])
def test_python_write_shapes_keep_true_violations(tmp_path, source):
    result, report = _gate(tmp_path, source)
    assert result.returncode == 1, result.stdout + result.stderr
    assert [w["field"] for w in report["violations"]] == ["coupling.confidence"]


def test_code_query_reports_invalid_python_as_unscanned(tmp_path):
    fixture = Path(__file__).parent / "fixtures" / "code_query_repo"
    shutil.copytree(fixture, tmp_path, dirs_exist_ok=True)
    (tmp_path / "src" / "admin.py").write_text('def unfinished(\n')
    report = code_query.cmd_orient(tmp_path, "src/admin.py", "checkout")
    assert report["applicability"] == "error"
    assert report["facts"] == []
    assert "Python syntax" in " ".join(report["warnings"])


def test_same_leaf_fields_in_one_invariant_keep_entity_identity():
    inv = sw.SingleWriterInvariant(
        "INV-owner-001", "", ["layer.cost_usd", "consult.cost_usd"], ["owner.py"], "src",
    )
    sites = sw.emit_write_sites("other.py", "consult.cost_usd = 1\n")
    assert [w.field for w in sw.match_writers(sites, inv)] == ["consult.cost_usd"]
