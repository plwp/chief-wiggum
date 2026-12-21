"""Upgrading Markdown boundaries preserves verified, unchanged baselines."""

import json
import subprocess
import sys
from pathlib import Path

import pytest
import ratchet
from chief_wiggum.hashing import hash_epic_definitions, stable_hash
from chief_wiggum.trace_links import find_suspect_links


def make_legacy_repo(tmp_path):
    epic = tmp_path / "docs" / "epics" / "upgrade"
    epic.mkdir(parents=True)
    text = "- **INV-upgrade-001**: Keep output.\n\n## Notes\n\nUnrelated text.\n"
    (epic / "invariants.md").write_text(text)
    # Independent oracle: the old block ran from the declaration to EOF.
    # Include a second declaration of the same ID to exercise aggregation.
    duplicate = "**INV-upgrade-001**: Also keep this guarantee.\n"
    (epic / "contracts.md").write_text(duplicate)
    legacy = stable_hash(*sorted([stable_hash(text.strip()), stable_hash(duplicate.strip())]))
    state = tmp_path / "docs" / "quality"
    state.mkdir()
    (state / "ratchet.json").write_text(json.dumps({"suites": [], "epic_docs": "docs/epics"}))
    cfg = ratchet.load_config(tmp_path)
    scorecard = {
        "pass_set": ["pytest::kept"], "tests_run": True,
        "contract_hashes": {"INV-upgrade-001": legacy},
        "verifier_test_hashes": {"tests/test_kept.py::test_kept": "kept-body"},
        "quality": {"unrelated": "kept"},
    }
    cfg.scorecard.write_text(json.dumps(scorecard))
    record = {
        "record_id": "rec-00001", "merged": True, "scorecard": scorecard,
        "amended": {}, "retired": [],
    }
    record["record_hash"] = stable_hash("genesis", json.dumps(record, sort_keys=True))
    ratchet.append_journal_line(cfg.journal, record)
    cfg.highwater.write_text(json.dumps(ratchet.derive_highwater([record])))
    sidecar = {"scanner_version": "validated-before-upgrade", "target_sha": "validated-sha", "links": [{
        "verb": "verifies", "target": "INV-upgrade-001", "file": "tests/test_kept.py",
        "line": 7, "source_kind": "test", "definition_hash": legacy,
        "definition_hash_version": "old-pipeline",
    }]}
    (state / "trace-links.json").write_text(json.dumps(sidecar))
    return cfg, epic, scorecard, sidecar


def migrate(cfg, *args):
    return subprocess.run(
        [sys.executable, str(Path(ratchet.__file__)), "migrate-definition-hashes",
         "--repo", str(cfg.repo), *args], capture_output=True, text=True,
    )


def snapshot(cfg):
    return {p.name: p.read_bytes() for p in cfg.state_dir.iterdir()}


def test_boundary_upgrade_migrates_journal_scorecard_and_links_once(tmp_path):
    cfg, epic, scorecard, sidecar = make_legacy_repo(tmp_path)
    original_journal = cfg.journal.read_bytes()
    before = snapshot(cfg)
    preview = migrate(cfg)
    assert preview.returncode == 0, preview.stderr
    assert snapshot(cfg) == before
    result = migrate(cfg, "--apply")
    assert result.returncode == 0, result.stderr
    current = hash_epic_definitions(epic)
    assert current != scorecard["contract_hashes"]
    records = ratchet.load_journal(cfg)  # verifies the entire retained chain
    assert cfg.journal.read_bytes().startswith(original_journal)
    assert len(records) == 2
    highwater = ratchet.derive_highwater(records)
    assert highwater["contract_hashes"] == current
    assert json.loads(cfg.highwater.read_text()) == highwater
    updated_scorecard = json.loads(cfg.scorecard.read_text())
    assert updated_scorecard == {**scorecard, "contract_hashes": current}
    assert ratchet.violations(updated_scorecard, highwater)["weakened_contracts"] == []
    updated_links = json.loads((cfg.state_dir / "trace-links.json").read_text())
    assert updated_links["target_sha"] == sidecar["target_sha"]
    assert updated_links["scanner_version"] == sidecar["scanner_version"]
    expected_link = dict(sidecar["links"][0], definition_hash=current["INV-upgrade-001"])
    assert {k: v for k, v in updated_links["links"][0].items() if k != "definition_hash_version"} == {
        k: v for k, v in expected_link.items() if k != "definition_hash_version"
    }
    assert find_suspect_links(updated_links, current) == []
    migrated = snapshot(cfg)
    assert migrate(cfg, "--apply").returncode == 0
    assert snapshot(cfg) == migrated
    # Real edits after migration must still trip both consumers.
    path = epic / "invariants.md"
    path.write_text(path.read_text().replace("Keep output.", "Output is optional."))
    changed = hash_epic_definitions(epic)
    assert ratchet.violations({**updated_scorecard, "contract_hashes": changed}, highwater)[
        "weakened_contracts"
    ] == ["INV-upgrade-001"]
    assert len(find_suspect_links(updated_links, changed)) == 1


@pytest.mark.parametrize("changed", ["definition", "scorecard", "sidecar"])
def test_upgrade_refuses_unverified_baselines_without_writing(tmp_path, changed):
    cfg, epic, _, _ = make_legacy_repo(tmp_path)
    if changed == "definition":
        path = epic / "invariants.md"
        path.write_text(path.read_text().replace("Keep output.", "Output is optional."))
    elif changed == "scorecard":
        doc = json.loads(cfg.scorecard.read_text())
        doc["contract_hashes"]["INV-upgrade-001"] = "unverified"
        cfg.scorecard.write_text(json.dumps(doc))
    else:
        path = cfg.state_dir / "trace-links.json"
        doc = json.loads(path.read_text())
        doc["links"][0]["definition_hash"] = "unverified"
        path.write_text(json.dumps(doc))
    before = snapshot(cfg)
    result = migrate(cfg, "--apply")
    assert result.returncode == 1, result.stderr
    assert "INV-upgrade-001" in result.stdout
    assert snapshot(cfg) == before
