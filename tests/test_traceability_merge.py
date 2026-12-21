"""PR #563's source boundaries and ID lookup compose with customer tracing."""

import json
import subprocess

import artifacts
import check_traceability as ct
import pytest


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


@pytest.fixture
def target(tmp_path, monkeypatch):
    monkeypatch.setenv("CHIEF_WIGGUM_USER_DIR", str(tmp_path / "cw"))
    root = tmp_path / "target"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    return root


def customer_record(root, *ids):
    write(artifacts.Resolver.resolve(root).customer_record(), json.dumps({
        "requirements": [{"id": rid, "words": "Keep the supplied value.",
                          "source": "synthetic-customer-message", "status": "agreed"}
                         for rid in ids],
    }))


def test_customer_review_honors_fixture_exclusions(target):
    customer_record(target, "REQ-1", "REQ-2")
    write(target / "fixtures/vendor/test_value.py",
          "# @cw-trace verifies REQ-1\ndef test_value():\n    assert value(1) == 1\n")
    write(target / "fixtures/vendor/value.py", "def value(n):\n    return n\n")
    write(target / "fixtures/vendor-extra/test_value.py",
          "# @cw-trace verifies REQ-2\ndef test_value():\n    assert value(2) == 2\n")
    write(target / "value.py", "def value(n):\n    return n\n")
    tasks = []

    def model(task):
        tasks.append(task)
        if task["kind"] == "assertions":
            return {"reviews": [{"file": t["file"], "line": t["line"],
                                 "verdict": "match", "reason": "Checks the supplied value."}
                                for t in task["tests"]]}
        return {"guards": []}

    epic = artifacts.Resolver.resolve(target).epic_dir("selected")
    write(epic / "contracts.md", "### CTR-local-001\n")
    assert ct.check(epic, target, requirement_model=model).customer_trace["outcome"] == "pass"
    tasks.clear()
    report = ct.check(epic, target, exclude=["fixtures/vendor"], requirement_model=model)
    assert report.customer_trace["untested_requirements"] == ["REQ-1"]
    assert report.customer_trace["outcome"] == "findings"
    assert report.customer_trace["errors"] == []
    assert [r["file"] for r in report.customer_trace["assertion_reviews"]] == [
        "fixtures/vendor-extra/test_value.py"]
    assert [t["file"] for t in tasks if t["kind"] == "guards"] == ["value.py"]


def test_sibling_headings_cannot_define_customer_requirements(target):
    customer_record(target, "REQ-1")
    resolver = artifacts.Resolver.resolve(target)
    epic = resolver.epic_dir("selected")
    write(epic / "contracts.md", "### CTR-local-001\n<!-- @cw-trace realizes REQ-1 REQ-99 -->\n")
    write(resolver.epic_dir("other") / "contracts.md", "### REQ-99\n### CTR-other-001\n")
    write(target / "handler.py", "# @cw-trace guards CTR-other-001\nvalue = 1\n")
    report = ct.check(epic, target, requirement_model=lambda task: {"guards": []})
    assert [f["target"] for f in report.dangling] == ["REQ-99"]
    assert report.defined == {"CTR-local-001": "CTR", "REQ-1": "REQ"}
    assert report.invalid_links == []
    assert not report.soundness_ok


def test_doc_only_sidecar_resolves_sibling_ids_from_target(target, capsys):
    artifacts.elect(target, "sidecar", "local")
    resolver = artifacts.Resolver.resolve(target)
    epic = resolver.epic_dir("selected")
    write(epic / "contracts.md", "### CTR-local-001\n<!-- @cw-trace realizes BR-other-001 -->\n")
    write(resolver.epic_dir("other") / "contracts.md", "### BR-other-001\n")
    args = [str(epic), "--target", str(target), "--gate", "soundness", "--format", "json"]
    rc = ct.main(args)
    report = json.loads(capsys.readouterr().out)
    assert report["dangling"] == []
    assert rc == 0
    assert report["defined"] == {"CTR-local-001": "CTR"}
    assert report["customer_trace"]["outcome"] == "inapplicable"
    # A sibling lookup must still reject an ID absent from the target's epics.
    write(resolver.epic_dir("other") / "contracts.md", "### BR-unrelated-001\n")
    assert ct.main(args) == 1
    assert [f["target"] for f in json.loads(capsys.readouterr().out)["dangling"]] == [
        "BR-other-001"]
