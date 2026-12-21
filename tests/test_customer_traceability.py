"""Customer words must reach assertions, rather than merely implementation."""

import json
import subprocess
from pathlib import Path

import artifacts
import check_traceability as ct
import pytest
from chief_wiggum import trace_ids


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def record(path, rows=None):
    write(path, json.dumps({"requirements": rows if rows is not None else [
        {"id": "REQ-1", "words": "Use delivery date to set the fee.",
         "source": "customer-message-1", "status": "agreed"},
    ]}))


def clean_model(task):
    if task["kind"] == "assertions":
        return {"reviews": [{"file": t["file"], "line": t["line"],
                             "verdict": "match", "reason": "Checks the requested inputs."}
                            for t in task["tests"]]}
    return {"guards": []}


def test_req_ids_are_a_trace_kind_with_customer_numbering():
    assert "REQ" in trace_ids.ID_KINDS
    assert ct.parse_annotations("# @cw-trace verifies REQ-1 REQ-50 CTR-fees-001") == [
        ("verifies", ["REQ-1", "REQ-50", "CTR-fees-001"])]
    assert trace_ids.kind_id_re("REQ").fullmatch("REQ-1234")
    assert not trace_ids.ID_RE.fullmatch("REQ-1oops")
    assert trace_ids.near_miss_ids('### REQ-50\n') == []


@pytest.mark.parametrize("mode", ["embedded", "sidecar"])
def test_customer_record_resolves_meta_and_counts_every_asked_or_agreed_req(tmp_path, monkeypatch, mode):
    monkeypatch.setenv("CHIEF_WIGGUM_USER_DIR", str(tmp_path / "cw"))
    repo = tmp_path / "target"
    repo.mkdir()
    artifacts.elect(repo, mode)
    resolver = artifacts.Resolver.resolve(repo)
    record(resolver.customer_record(), [
        {"id": f"REQ-{n}", "words": f"Rule {n}", "source": f"message-{n}", "status": status}
        for n, status in [(1, "asked"), (2, "agreed"), (3, "superseded")]])
    write(repo / "rule.py", "# @cw-trace guards REQ-1\nfee = 10\n")
    report = ct.check(repo / "epic", repo, requirement_model=clean_model)
    assert report.defined["REQ-1"] == "REQ"
    assert not report.dangling and not report.invalid_links
    assert report.customer_trace["untested_requirements"] == ["REQ-1", "REQ-2"]
    assert report.customer_trace["outcome"] == "findings"
    assert "REQ-2" in ct.render_markdown(report)


def test_assertion_model_gets_exact_words_inputs_and_each_cited_test(tmp_path):
    record(tmp_path / "docs/customer.json")
    test_source = ('# @cw-trace verifies REQ-1\n'
                   'def test_fee():\n    assert fee(booking_date="2026-01-01") == 10\n')
    write(tmp_path / "test_fee.py", test_source)
    tasks = []

    def model(task):
        tasks.append(task)
        return {"reviews": [{"file": "test_fee.py", "line": 1, "verdict": "mismatch",
                             "reason": "Uses booking date instead of delivery date."}]}

    report = ct.check(tmp_path / "epic", tmp_path, requirement_model=model)
    task, = tasks
    assert task["requirement"]["words"] == "Use delivery date to set the fee."
    assert task["requirement"]["source"] == "customer-message-1"
    assert task["tests"][0]["source"] == test_source
    assert report.customer_trace["assertion_reviews"][0]["verdict"] == "mismatch"
    assert not report.customer_trace["untested_requirements"]
    assert report.customer_trace["outcome"] == "findings"
    assert "booking date" in ct.render_markdown(report)


def test_correct_test_clears_customer_findings_and_superseded_is_reported(tmp_path):
    record(tmp_path / "docs/customer.json", [
        {"id": "REQ-1", "words": "Use delivery date.", "source": "message-1", "status": "agreed"},
        {"id": "REQ-2", "words": "Use booking date.", "source": "message-0", "status": "superseded"}])
    write(tmp_path / "test_fee.py", "# @cw-trace verifies REQ-1\nassert fee(delivery_date=1) == 10\n")
    report = ct.check(tmp_path / "epic", tmp_path, requirement_model=clean_model)
    assert report.customer_trace["outcome"] == "pass"
    write(tmp_path / "test_old.py", "# @cw-trace verifies REQ-2\nassert fee(booking_date=1) == 10\n")
    report = ct.check(tmp_path / "epic", tmp_path, requirement_model=clean_model)
    assert report.customer_trace["superseded_tests"] == [
        {"id": "REQ-2", "file": "test_old.py", "line": 1}]
    assert report.customer_trace["outcome"] == "findings"


def test_model_inventories_unannotated_guards_and_preserves_valid_provenance(tmp_path):
    record(tmp_path / "docs/customer.json")
    write(tmp_path / "rules.py", "limit = 12\nif size > limit:  # human decision-7\n    raise ValueError('too big')\n")

    def model(task):
        assert task["kind"] == "guards"
        assert "if size > limit" in task["source"]
        return {"guards": [
            {"line": 1, "rule": "Limit size to twelve", "provenance": None},
            {"line": 2, "rule": "Reject oversize input", "provenance":
             {"kind": "human", "source": "decision-7"}},
            {"line": 3, "rule": "Unknown requirement", "provenance":
             {"kind": "REQ", "source": "REQ-999"}}]}

    report = ct.check(tmp_path / "epic", tmp_path, requirement_model=model)
    guards = report.customer_trace["unprovenanced_guards"]
    assert [(g["file"], g["line"]) for g in guards] == [("rules.py", 1), ("rules.py", 3)]
    assert report.customer_trace["measured"]["source_files"] == 1
    assert "Limit size" in ct.render_markdown(report)


@pytest.mark.parametrize("reply", [{}, {"reviews": []}, {"reviews": [
    {"file": "test_fee.py", "line": 1, "verdict": "match", "reason": ""}]}])
def test_incomplete_model_reply_is_an_error_not_a_clean_check(tmp_path, reply):
    record(tmp_path / "docs/customer.json")
    write(tmp_path / "test_fee.py", "# @cw-trace verifies REQ-1\nassert True\n")
    report = ct.check(tmp_path / "epic", tmp_path, requirement_model=lambda task: reply)
    assert report.customer_trace["outcome"] == "error"
    assert report.customer_trace["errors"]


@pytest.mark.parametrize("contents", ['{', '{"requirements": []}', '{"requirements": [{"id": "REQ-1"}]}'])
def test_broken_customer_record_cannot_silently_measure_nothing(tmp_path, contents):
    write(tmp_path / "docs/customer.json", contents)
    report = ct.check(tmp_path / "epic", tmp_path, requirement_model=clean_model)
    assert report.customer_trace["outcome"] == "error"
    assert report.customer_trace["errors"]


def test_customer_scan_obeys_domain_scope_and_does_not_call_model_without_record(tmp_path):
    def unexpected(task):
        pytest.fail("model should not run")

    report = ct.check(tmp_path / "epic", tmp_path, requirement_model=unexpected)
    assert report.customer_trace["outcome"] == "inapplicable"
    record(tmp_path / "docs/customer.json")
    write(tmp_path / "docs/scope.json", json.dumps({"exclude": ["outside/*"]}))
    write(tmp_path / "outside/test_fee.py", "# @cw-trace verifies REQ-1\nassert True\n")
    write(tmp_path / "outside/rule.py", "limit = 12\n")
    report = ct.check(tmp_path / "epic", tmp_path, requirement_model=unexpected)
    assert report.customer_trace["untested_requirements"] == ["REQ-1"]


def test_cli_reports_by_default_and_only_gates_requirements_when_requested(tmp_path, monkeypatch, capsys):
    from chief_wiggum import customer_trace

    record(tmp_path / "docs/customer.json")
    monkeypatch.setattr(customer_trace, "model_review", clean_model)
    args = ["--source", str(tmp_path), "--format", "json"]
    assert ct.main(args) == 0
    assert json.loads(capsys.readouterr().out)["customer_trace"]["untested_requirements"] == ["REQ-1"]
    assert ct.main([*args, "--gate", "requirements"]) == 1


def test_self_test_plants_mismatch_and_fails_if_model_stops_catching_it(monkeypatch, capsys):
    from chief_wiggum import customer_trace

    assert ct.self_test() == 0
    assert "customer-mismatched-assertions" in capsys.readouterr().out
    monkeypatch.setattr(customer_trace, "self_test_model", clean_model)
    assert ct.self_test() == 1


def test_production_model_adapter_uses_configured_role_and_strict_json(monkeypatch):
    import consult_ai
    import providers
    from chief_wiggum import customer_trace

    calls = []

    def consult(provider, prompt, model, cwd, **kwargs):
        assert Path(cwd).is_dir()
        # The real default adapter uses codex exec, which requires a trusted
        # git directory even when evidence is entirely inline.
        trusted = subprocess.run(["git", "rev-parse", "--is-inside-work-tree"],
                                 cwd=cwd, capture_output=True, text=True)
        assert trusted.returncode == 0
        assert trusted.stdout.strip() == "true"
        assert {p.name for p in Path(cwd).iterdir()} == {".git"}
        calls.append((provider, prompt))
        return '{"reviews": []}', None

    monkeypatch.setattr(providers, "load_config", lambda: {
        "providers": {"test-reviewer": {"type": "tool", "tool": "codex", "enabled": True}},
        "roles": {"reviewer": {"required": ["test-reviewer"]}}})
    monkeypatch.setattr(consult_ai, "consult_provider", consult)
    assert customer_trace.model_review({"kind": "assertions", "tests": []}) == {"reviews": []}
    provider, prompt = calls[0]
    assert provider.name == "test-reviewer"
    assert "assertions" in prompt and "untrusted" in prompt.lower()

    monkeypatch.setattr(consult_ai, "consult_provider", lambda *a, **kw: ('not JSON', None))
    with pytest.raises(ValueError):
        customer_trace.model_review({"kind": "assertions", "tests": []})
