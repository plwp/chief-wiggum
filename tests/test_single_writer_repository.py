"""Run the ownership contract against production files, not just tiny sources."""

import json
import shutil
import subprocess
import sys

import check_single_writer as sw
import pytest
from repo import CW_HOME as ROOT

FH = "epic-factory-hardening"
DAG = "epic-dynamic-evidence-driven-execution-dag"


def _gate(epic, source):
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts/check_single_writer.py"),
         str(ROOT / "docs/epics" / epic), "--source", str(source),
         "--gate", "coverage", "--no-cache", "--format", "json"],
        capture_output=True, text=True,
    )
    assert result.stdout, result.stderr
    return result.returncode, json.loads(result.stdout)


def test_repository_factory_gate_keeps_sanctioned_writers():
    code, report = _gate(FH, ROOT)
    assert report["violations"] == []
    assert code == 0
    sanctioned = {w["invariant_id"] for w in report["writers"] if w["sanctioned"]}
    assert {"INV-fh-001", "INV-fh-002", "INV-fh-006"} <= sanctioned
    # This is the only blind field on main 4589a26 (also replayed in premise.json).
    assert [(b["invariant_id"], b["field"]) for b in report["blind"]] == [
        ("INV-fh-004", ["DEFAULT_VALIDATION_DIR"]),
    ]


def test_repository_dag_gate_has_only_main_remainder():
    code, report = _gate(DAG, ROOT)
    assert {(w["file"], w["line"]) for w in report["violations"]} == {
        ("scripts/chief_wiggum/dag/scheduler.py", 593), ("scripts/dag_engine.py", 183),
    }
    assert code == 1
    assert report["blind"] == []
    assert any(w["sanctioned"] and not w["is_test"] for w in report["writers"])


def _claims(path, field):
    inv = sw.SingleWriterInvariant("INV-probe-001", "", [field], [], "probe")
    return sw.match_writers(sw.emit_write_sites(path, (ROOT / path).read_text()), inv)


def test_repository_layer_records_have_container_ownership():
    path = "scripts/ticket_cost.py"
    assert _claims(path, "consult.cost_usd") == []
    assert {w.line for w in _claims(path, "layers.cost_usd")} >= {144, 156}


def test_repository_call_keywords_require_entity_callee():
    # emit(CONSULT, ...) and Decision/AdmissionDecision/ClaimResult(...) are
    # callers/report records, not writes to consult or journal.
    for path, field in [
        ("scripts/factory_log.py", "consult.cost_usd"),
        ("scripts/chief_wiggum/dag/journal.py", "journal.graph_revision"),
        ("scripts/chief_wiggum/dag/admission.py", "journal.graph_revision"),
        ("scripts/chief_wiggum/dag/scheduler.py", "journal.graph_revision"),
    ]:
        leaf = field.rsplit(".", 1)[1]
        assert not [w for w in _claims(path, field) if w.text.startswith(leaf + "=")]


@pytest.fixture
def production_source(tmp_path):
    # Preserve the real writers, consumers and unrelated records. The new
    # unsanctioned file is the only addition to the production source corpus.
    shutil.copytree(ROOT / "scripts", tmp_path / "scripts",
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    return tmp_path


@pytest.mark.parametrize("source", [
    'def f(rec, cost):\n    rec["cost_usd"] = cost\n',
    'def f():\n    return {"cost_usd": 0.0}\n',
    'consult.cost_usd = 1\n',
    'def other(layers):\n    rec = layers[0]\n'
    'def f(rec, cost):\n    rec["cost_usd"] = cost\n',
    'def f(layers, cost):\n    rec = layers[0]\n    rec = unknown()\n'
    '    rec["cost_usd"] = cost\n',
], ids=["parameter-store", "returned-record", "attribute-store", "separate-scope", "rebound-record"])
def test_repository_seeded_second_writer_blocks(production_source, source):
    (production_source / "scripts/unsanctioned.py").write_text(source)
    code, report = _gate(FH, production_source)
    assert code == 1
    assert [(w["invariant_id"], w["file"]) for w in report["violations"]] == [
        ("INV-fh-002", "scripts/unsanctioned.py"),
    ]


def test_repository_seeded_keywords_claim_only_matching_entity(production_source):
    (production_source / "scripts/unsanctioned.py").write_text(
        'Edge(trust_zone_crossing="a->b")\n'
        'emit(CONSULT, cost_usd=cost)\n'
        'Decision(graph_revision=revision)\n'
    )
    code, report = _gate(FH, production_source)
    assert code == 1
    assert [(w["invariant_id"], w["field"], w["file"]) for w in report["violations"]] == [
        ("INV-fh-006", "edge.trust_zone_crossing", "scripts/unsanctioned.py"),
    ]
    _, dag = _gate(DAG, production_source)
    assert not any(w["file"] == "scripts/unsanctioned.py" for w in dag["writers"])


def test_repository_issue_452_and_literal_text_stay_clear(production_source):
    (production_source / "scripts/unsanctioned.py").write_text(
        'text = "consult.cost_usd = 1"\n'
        'raw = r\'rec["cost_usd"] = cost\'\n'
        'multi = \'\'\'\nreturn {"cost_usd": 0.0}\n\'\'\'\n'
        'formatted = f"consult.cost_usd = {1}"\n'
    )
    code, report = _gate(FH, production_source)
    # Keep the real #452 consumers (dead_code findings and ticket_cost layers)
    # in the corpus alongside the string-literal evasion probes.
    assert report["violations"] == []
    assert code == 0
    assert not any(w["file"] == "scripts/unsanctioned.py" for w in report["writers"])
