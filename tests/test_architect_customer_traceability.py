"""Execute the architect's soundness check against customer-backed contracts."""

import json
import os
import subprocess
import sys
from pathlib import Path

import artifacts
import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("mode", ["embedded", "sidecar"])
def test_architect_soundness_resolves_customer_requirements(tmp_path, monkeypatch, mode):
    monkeypatch.setenv("CHIEF_WIGGUM_USER_DIR", str(tmp_path / "cw"))
    target = tmp_path / "target"
    target.mkdir()
    (target / "test_previous.py").write_text(
        "# @cw-trace verifies CTR-previous-001\ndef test_previous():\n    assert previous() == 1\n")
    artifacts.elect(target, mode)
    resolver = artifacts.Resolver.resolve(target)
    record = resolver.customer_record()
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(json.dumps({"requirements": [{
        "id": "REQ-1", "words": "Use delivery date.",
        "source": "synthetic-message", "status": "agreed",
    }]}))
    if mode == "sidecar":
        # An unrelated source-link store must not enter a doc-only check.
        store = resolver.quality_dir() / "external-links.json"
        store.parent.mkdir(parents=True, exist_ok=True)
        store.write_text("not JSON")
    # Architecture artifacts are still staged outside the target, before code
    # for this epic exists. Only the target's customer record defines REQ-1.
    epic = tmp_path / "staged-epic"
    epic.mkdir()
    (epic / "contracts.md").write_text(
        "### CTR-fee-001\n<!-- @cw-trace realizes REQ-1 -->\nUse delivery date.\n")
    workflow = (ROOT / ".claude/commands/architect.md").read_text().replace("\\\n", " ")
    command = next(line for line in workflow.splitlines()
                   if '"$CW_HOME/scripts/check_traceability.py"' in line)
    env = {**os.environ, "CW_PY": sys.executable, "CW_HOME": str(ROOT),
           "CW_TMP": str(epic), "TARGET_REPO": str(target)}

    result = subprocess.run(["bash", "-c", command + " --format json"], cwd=target, env=env,
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    payload = json.loads(result.stdout)
    assert payload["defined"]["REQ-1"] == "REQ"
    assert payload["dangling"] == []
    assert payload["customer_trace"]["outcome"] == "inapplicable"
    assert payload["customer_trace"]["errors"] == []

    # Suppressing all REQ dangling findings would wrongly pass this case.
    record.unlink()
    result = subprocess.run(["bash", "-c", command + " --format json"], cwd=target, env=env,
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 1, result.stdout + result.stderr
    assert [a["target"] for a in json.loads(result.stdout)["dangling"]] == ["REQ-1"]

    # Resolving definitions alone must not claim a requirements test scan ran.
    result = subprocess.run(["bash", "-c", command + " --gate requirements"],
                            cwd=target, env=env, capture_output=True, text=True, timeout=30)
    assert result.returncode == 2, result.stdout + result.stderr
    assert "requires --source" in result.stderr
