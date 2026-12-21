"""Claim-grounding behaviour, including hostile votes and missing instruments."""
import importlib
import json
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.fixture
def cc():
    return importlib.import_module("check_claims")


@pytest.fixture
def config():
    return {
        "version": 1,
        "providers": {
            "first": {"type": "tool", "tool": "claude", "enabled": True,
                      "vendor_family": "anthropic"},
            "second": {"type": "tool", "tool": "codex", "enabled": True,
                       "vendor_family": "openai"},
        },
        "roles": {
            "claim_extractor": {"required": ["first"], "optional": []},
            "verifier": {"required": ["first", "second"], "optional": []},
        },
    }


def execute(provider, prompt):
    """Transport fake: returns structured votes, never decides the gate result."""
    payload = json.loads(prompt.split("INPUT_JSON\n", 1)[1])
    if "artifact" in payload:
        return json.dumps({"claims": []})
    return json.dumps({"verdict": "supported", "quote": payload["snapshot"]})


def run(cc, tmp_path, config, text="The count is 12 (evidence.txt:1).", worker=execute):
    artifact = tmp_path / "brief.md"
    artifact.write_text(text)
    evidence = tmp_path / "evidence.txt"
    if not evidence.exists():
        evidence.write_text("The count is 12.\n")
    return cc.check(artifact, repo=tmp_path, config=config, execute=worker)


def test_deterministic_union_keeps_every_trigger_when_model_omits(cc):
    text = 'On 2026-10-25, 1,234 requests used 2.5 GB; "ready". See https://example.org and src/app.py:42.'
    claims = cc.extract(text, "brief", {"claims": []})
    covered = {anchor["text"] for claim in claims for anchor in claim["anchors"]}
    for token in ("2026-10-25", "1,234", "2.5", "https://example.org", "src/app.py:42", '"'):
        assert token in covered
    assert all(claim["id"].startswith("CLM-brief-") for claim in claims)


def test_model_pass_adds_non_numeric_atomic_claim_and_preserves_author_source(cc):
    text = "Rain causes flooding (evidence.txt:1)."
    claims = cc.extract(text, "brief", {"claims": [{"text": "Rain causes flooding",
                        "type": "causal", "sources": ["evidence.txt:1"]}]})
    assert any(c["text"] == "Rain causes flooding" and c["type"] == "causal"
               and c["sources"] == ["evidence.txt:1"] for c in claims)


def test_web_research_types_follow_model_and_remain_groundable(cc):
    source = "https://www.abs.gov.au/x"
    snapshots = {source: {"status": "retrieved", "excerpt": "25 million residents"}}
    required = ["first", "second"]
    families = {"first": "anthropic", "second": "openai"}
    votes = [{"provider": name, "status": "ok", "verdict": "supported",
              "quote": "25 million residents"} for name in required]
    for prefix in ("We use", "We have", "We can cite", "Our service cites"):
        text = f"{prefix} the ABS figure of 25 million residents ({source})."
        for model_type in (None, "number", "citation"):
            model = {"claims": [] if model_type is None else [
                {"text": text, "type": model_type, "sources": [source]}]}
            claims = cc.extract(text, "brief", model)
            assert claims
            if model_type:
                assert any(c["text"] == text and c["type"] == model_type for c in claims)
            assert all(c["type"] != "capability-of-us" for c in claims)
            assert all(cc.adjudicate(c, snapshots, votes, required, families) == "grounded"
                       for c in claims)


def test_capability_claims_follow_model_and_need_repo_evidence(cc):
    # Words alone are not structural anchors or a semantic classification.
    assert cc.extract("We can deploy automatically.", "brief", {"claims": []}) == []
    source = "https://example.org/deployment"
    text = f"Automatic deployment is supported ({source})."
    claims = cc.extract(text, "brief", {"claims": [
        {"text": text, "type": "capability-of-us", "sources": [source]}]})
    capability = next(c for c in claims if c["type"] == "capability-of-us")
    snapshots = {source: {"status": "retrieved", "excerpt": "Automatic deployment is supported"}}
    required = ["first", "second"]
    families = {"first": "anthropic", "second": "openai"}
    votes = [{"provider": name, "status": "ok", "verdict": "supported",
              "quote": "Automatic deployment is supported"} for name in required]
    assert cc.adjudicate(capability, snapshots, votes, required, families) == "unsourced"
    repo_source = "deployment.txt:1"
    capability = {**capability, "sources": [repo_source]}
    snapshots = {repo_source: {**snapshots[source], "repo_path": "deployment.txt"}}
    assert cc.adjudicate(capability, snapshots, votes, required, families) == "grounded"


def test_model_cannot_invent_claims_or_citations(cc):
    with pytest.raises(ValueError):
        cc.extract("Rain causes flooding.", "brief", {"claims": [
            {"text": "Rain causes flooding", "type": "causal", "sources": ["invented.txt:1"]}]})


def test_two_families_ground_and_snapshot_hashes_bind_evidence(cc, tmp_path, config):
    result = run(cc, tmp_path, config)
    assert result["ok"] is True
    assert result["counts"]["grounded"] == len(result["claims"]) > 0
    assert {v["family"] for v in result["claims"][0]["votes"]} == {"anthropic", "openai"}
    out = cc.output_dir(tmp_path / "brief.md", tmp_path)
    snapshot = result["snapshots"]["evidence.txt:1"]
    import hashlib
    assert hashlib.sha256((out / snapshot["path"]).read_bytes()).hexdigest() == snapshot["sha256"]
    for stage in ("extraction.json", "snapshots.json", "votes.json", "claims.json", "report.md"):
        assert (out / stage).is_file()


def test_planted_false_number_fails_real_adjudication(cc, tmp_path, config):
    def contradict(provider, prompt):
        payload = json.loads(prompt.split("INPUT_JSON\n", 1)[1])
        if "artifact" in payload:
            return '{"claims": []}'
        return json.dumps({"verdict": "contradicted", "quote": "The count is 12."})
    result = run(cc, tmp_path, config, "The count is 99 (evidence.txt:1).", contradict)
    assert result["ok"] is False
    assert result["counts"]["false"] > 0


@pytest.mark.parametrize("bad", ["same-family", "missing-family", "disabled", "silence", "invalid-quote", "echo"])
def test_no_quorum_or_bad_evidence_never_grounds(cc, tmp_path, config, bad):
    if bad == "same-family":
        config["providers"]["second"]["vendor_family"] = "anthropic"
    if bad == "missing-family":
        config["providers"]["second"].pop("vendor_family")
    if bad == "disabled":
        config["providers"]["second"]["enabled"] = False
    def worker(provider, prompt):
        payload = json.loads(prompt.split("INPUT_JSON\n", 1)[1])
        if "artifact" in payload:
            return '{"claims": []}'
        if provider.name == "second":
            if bad == "silence":
                raise TimeoutError("no voice")
            if bad == "invalid-quote":
                return '{"verdict":"supported","quote":"invented supporting sentence"}'
            if bad == "echo":
                return json.dumps({"verdict": "supported", "quote": payload["claim"]})
        return execute(provider, prompt)
    result = run(cc, tmp_path, config, worker=worker)
    assert result["ok"] is False
    assert result["counts"]["grounded"] == 0


def test_optional_contradiction_is_not_hidden(cc, tmp_path, config):
    config["roles"]["verifier"] = {"required": ["first", "second"], "optional": ["third"]}
    config["providers"]["third"] = {"type": "tool", "tool": "openrouter", "enabled": True,
                                       "vendor_family": "deepseek"}
    def worker(provider, prompt):
        if provider.name == "third":
            return '{"verdict":"contradicted","quote":"The count is 12."}'
        return execute(provider, prompt)
    assert run(cc, tmp_path, config, worker=worker)["counts"]["false"] > 0


def test_disagreement_records_one_direction_question_on_rerun(cc, tmp_path, config):
    def worker(provider, prompt):
        if provider.name == "second":
            return '{"verdict":"partly","quote":"The count is 12."}'
        return execute(provider, prompt)
    result = run(cc, tmp_path, config, worker=worker)
    assert result["counts"]["disputed"] > 0
    run(cc, tmp_path, config, worker=worker)
    import direction_gate
    questions = direction_gate.load(direction_gate.ledger_path(tmp_path))
    assert len(questions) == result["counts"]["disputed"]
    assert all(q["kind"] == "question" and "CLM-" in q["question"] for q in questions)
    assert len(direction_gate.blocking(questions, None)) == len(questions)


@pytest.mark.parametrize("text,status", [
    ("There are 12 agents.", "unsourced"),
    ("There are 12 agents (missing.txt:1).", "unretrievable"),
    ("We can deploy automatically (https://example.org).", "unsourced"),
])
def test_missing_sources_and_capabilities_fail_closed(cc, tmp_path, config, text, status):
    def worker(provider, prompt):
        if '"artifact"' in prompt and text.startswith("We can"):
            return json.dumps({"claims": [{"text": text, "type": "capability-of-us",
                                         "sources": ["https://example.org"]}]})
        return execute(provider, prompt)
    result = run(cc, tmp_path, config, text, worker)
    assert result["ok"] is False
    assert result["counts"][status] > 0


def test_verifiers_receive_identical_claim_and_snapshot_only(cc, tmp_path, config):
    prompts = []
    def worker(provider, prompt):
        if '"artifact"' not in prompt:
            prompts.append(prompt)
        return execute(provider, prompt)
    result = run(cc, tmp_path, config, "AUTHOR_REASONING_SECRET\nThe count is 12 (evidence.txt:1).", worker)
    assert result["ok"] is True
    assert len(prompts) == 2
    assert prompts[0] == prompts[1]
    payload = json.loads(prompts[0].split("INPUT_JSON\n", 1)[1])
    assert set(payload) == {"claim", "snapshot"}
    assert "AUTHOR_REASONING_SECRET" not in prompts[0]


def test_cache_reuses_votes_but_source_and_model_changes_recheck(cc, tmp_path, config):
    calls = []
    def worker(provider, prompt):
        if '"artifact"' not in prompt:
            calls.append(provider.name)
        return execute(provider, prompt)
    first = run(cc, tmp_path, config, worker=worker)
    run(cc, tmp_path, config, worker=worker)
    assert len(calls) == 2
    (tmp_path / "evidence.txt").write_text("The count is 13.\n")
    run(cc, tmp_path, config, worker=worker)
    assert len(calls) == 4
    config["providers"]["second"]["model"] = "new-model"
    run(cc, tmp_path, config, worker=worker)
    assert len(calls) == 6
    assert first["claims"][0]["id"] == run(cc, tmp_path, config, worker=worker)["claims"][0]["id"]


def test_empty_and_failed_extraction_are_not_clean(cc, tmp_path, config):
    empty = run(cc, tmp_path, config, "# Brief\n")
    assert empty["ok"] is False
    def broken(provider, prompt):
        if '"artifact"' in prompt:
            raise RuntimeError("extractor unavailable")
        return execute(provider, prompt)
    result = run(cc, tmp_path, config, worker=broken)
    assert result["ok"] is False
    assert result["errors"]


def test_http_snapshot_is_fetched_again_and_api_query_failures_are_visible(cc, tmp_path):
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200 if self.path == "/source" else 404)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"<p>The count is 12.</p>")
        def log_message(self, *args):
            pass
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{server.server_port}/source"
        snap = cc.retrieve(url, tmp_path, tmp_path / "out")
        assert snap["status"] == "retrieved"
        assert "The count is 12." in snap["excerpt"]
        bad = cc.retrieve(url + "/missing", tmp_path, tmp_path / "out")
        assert bad["status"] == "unretrievable"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_file_ranges_dataset_queries_and_path_boundaries(cc, tmp_path):
    import sqlite3
    (tmp_path / "evidence.txt").write_text("first\nsecond\nthird\n")
    assert cc.retrieve("evidence.txt:2-3", tmp_path, tmp_path / "out")["excerpt"] == "second\nthird"
    assert cc.retrieve("../outside.txt:1", tmp_path, tmp_path / "out")["status"] == "unretrievable"
    with sqlite3.connect(tmp_path / "data.db") as db:
        db.execute("CREATE TABLE counts (n INTEGER)")
        db.execute("INSERT INTO counts VALUES (12)")
    sources = {"source:counts": {"kind": "dataset", "path": "data.db", "query": "SELECT n FROM counts"}}
    snap = cc.retrieve("source:counts", tmp_path, tmp_path / "out", sources)
    assert snap["status"] == "retrieved" and "12" in snap["excerpt"]
    sources["source:counts"]["query"] = "DELETE FROM counts"
    assert cc.retrieve("source:counts", tmp_path, tmp_path / "out", sources)["status"] == "unretrievable"


def test_cli_reports_by_default_and_gate_refuses_unsupported(cc, tmp_path, config, monkeypatch, capsys):
    artifact = tmp_path / "brief.md"
    artifact.write_text("There are 12 agents.")
    cfg = tmp_path / "providers.json"
    cfg.write_text(json.dumps(config))
    monkeypatch.setattr(cc, "live_execute", execute)
    args = [str(artifact), "--repo", str(tmp_path), "--config", str(cfg)]
    assert cc.main(args) == 0
    assert "unsourced" in capsys.readouterr().out
    assert cc.main([*args, "--gate"]) == 1


def test_self_test_catches_seven_classes_and_detects_a_broken_adjudicator(cc, monkeypatch):
    trials = cc.self_test()
    assert set(trials) == {"wrong-number", "fabricated-citation", "irrelevant-citation",
                           "misattributed-quote", "stale-date", "echo-author", "capability-no-evidence"}
    assert all(trials.values())
    monkeypatch.setattr(cc, "adjudicate", lambda *args, **kwargs: "grounded")
    assert not all(cc.self_test().values())


def test_self_test_cli_runs_without_models():
    result = subprocess.run([sys.executable, "scripts/check_claims.py", "--self-test"],
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "7/7" in result.stdout


def test_dates_units_and_single_quotes_have_deterministic_anchors(cc):
    claims = cc.extract("On 25 Oct 2026, 2.5 GB was called 'ready'.", "brief", {"claims": []})
    anchors = {a["text"] for c in claims for a in c["anchors"]}
    assert {"25 Oct 2026", "2.5 GB", "'"}.issubset(anchors)


def test_extractor_cannot_borrow_a_source_from_an_unrelated_claim(cc):
    text = "Rain causes flooding.\nThe sun is hot (evidence.txt:1)."
    with pytest.raises(ValueError):
        cc.extract(text, "brief", {"claims": [{"text": "Rain causes flooding", "type": "causal",
                                               "sources": ["evidence.txt:1"]}]})


def test_invalid_cached_votes_are_retried(cc, tmp_path, config):
    calls = []
    def worker(provider, prompt):
        if '"artifact"' not in prompt:
            calls.append(provider.name)
        return execute(provider, prompt)
    run(cc, tmp_path, config, worker=worker)
    path = cc.output_dir(tmp_path / "brief.md", tmp_path) / "claims.json"
    cache = json.loads(path.read_text())
    cache["claims"][0]["votes"][0]["quote"] = "fabricated span"
    path.write_text(json.dumps(cache))
    assert run(cc, tmp_path, config, worker=worker)["ok"] is True
    assert len(calls) == 4


def test_self_test_requires_a_working_clean_control(cc, monkeypatch):
    monkeypatch.setattr(cc, "adjudicate", lambda *args, **kwargs: "unverified")
    assert not any(cc.self_test().values())


def test_facts_loader_rechecks_votes_and_snapshot_bytes(cc, tmp_path, config):
    run(cc, tmp_path, config)
    artifact = tmp_path / "brief.md"
    assert len(cc.load_grounded(artifact, repo=tmp_path, config=config)) == 1
    path = cc.output_dir(artifact, tmp_path) / "claims.json"
    report = json.loads(path.read_text())
    # A forged summary/verdict cannot turn an unsupported vote into a fact.
    report["claims"][0]["votes"][0]["verdict"] = "not_in_source"
    path.write_text(json.dumps(report))
    assert cc.load_grounded(artifact, repo=tmp_path, config=config) == []
    run(cc, tmp_path, config)
    report = json.loads(path.read_text())
    snap = next(iter(report["snapshots"].values()))
    (path.parent / snap["excerpt_path"]).write_text("tampered")
    with pytest.raises(ValueError, match="snapshot"):
        cc.load_grounded(artifact, repo=tmp_path, config=config)


def test_live_transport_preserves_observed_model_and_isolates_working_directory(cc, monkeypatch):
    from types import SimpleNamespace

    import consult_ai
    import providers
    seen = []
    def consult(provider, prompt, model, cwd, **kwargs):
        directory = Path(cwd)
        seen.append(directory)
        assert (directory / ".git").is_dir()
        assert sorted(p.name for p in directory.iterdir()) == [".git"]
        return '{"verdict":"supported","quote":"evidence"}', SimpleNamespace(resolved_model="observed-model")
    monkeypatch.setattr(consult_ai, "consult_provider", consult)
    provider = providers.Provider(name="voice", type="tool", enabled=True, tool="codex")
    response = cc.live_execute(provider, "claim and evidence")
    assert response[1].resolved_model == "observed-model"
    assert all(not p.exists() for p in seen)


def test_numbers_inside_identifiers_are_not_dropped(cc):
    claims = cc.extract("Version v7 meets REQ50 with a 0.25ms target.", "brief", {"claims": []})
    anchors = {a["text"] for c in claims for a in c["anchors"] if a["type"] == "number"}
    assert {"7", "50", "0.25"}.issubset(anchors)


def test_a_valid_contradiction_is_not_hidden_by_another_voice_error(cc, tmp_path, config):
    def worker(provider, prompt):
        if '"artifact"' in prompt:
            return '{"claims": []}'
        if provider.name == "first":
            raise TimeoutError("no voice")
        return '{"verdict":"contradicted","quote":"The count is 12."}'
    report = run(cc, tmp_path, config, "The count is 99 (evidence.txt:1).", worker)
    assert report["counts"]["false"] > 0
    assert report["ok"] is False



def test_clean_gate_requires_a_passing_promotion_record(cc, tmp_path, config, monkeypatch, capsys):
    import check_gate_validation

    artifact = tmp_path / "brief.md"
    artifact.write_text("The count is 12 (evidence.txt:1).")
    (tmp_path / "evidence.txt").write_text("The count is 12.\n")
    cfg = tmp_path / "providers.json"
    cfg.write_text(json.dumps(config))
    monkeypatch.setattr(cc, "live_execute", execute)
    args = [str(artifact), "--repo", str(tmp_path), "--config", str(cfg), "--gate"]
    assert cc.main(args) == 2
    assert capsys.readouterr().err == (
        "Blocking promotion requires a passing validation/check_claims.json record.\n")
    # Test the CLI's passing-validation boundary as well as its refusal. The
    # validation protocol itself is exercised in test_check_gate_validation.py.
    def validated(gate, validation_dir):
        return check_gate_validation.GateValidationReport(
            gate=gate, validation_dir=str(validation_dir), record_found=True,
            status_field="passed")
    monkeypatch.setattr(check_gate_validation, "check", validated)
    assert cc.main(args) == 0
    assert capsys.readouterr().err == ""
