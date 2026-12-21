"""Agent guesses stay visible, provisional, and subordinate to human evidence."""

import json
import subprocess
import sys
from pathlib import Path

import check_traceability as trace

ROOT = Path(__file__).resolve().parents[1]
ASM = "ASM-booking-001"


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def ledger(epic, **changes):
    entry = dict(id=ASM, statement="Stays last at most 14 nights.", agent="planning-agent",
                 date="2026-12-20", used_in=["rules.md:1", "settings.py:2"],
                 data_test="Query real stays longer than 14 nights; any row disproves this.",
                 settling_question="Is there a maximum stay length?", **{"class": "agent"},
                 status="unverified")
    entry.update(changes)
    return write(epic / "assumptions.json", json.dumps({"assumptions": [entry]}))


def cli(*args):
    return subprocess.run([sys.executable, str(ROOT / "scripts/assumptions.py"), *map(str, args)],
                          capture_output=True, text=True)


def test_planted_limit_is_reported_in_json_and_text_without_blocking(tmp_path):
    epic = tmp_path / "epic"
    write(epic / "rules.md", "Limit: stays last at most 14 nights.\n")
    report = trace.check(epic)
    findings = report.to_dict().get("unprovenanced_claims", [])
    assert any(f["file"] == "rules.md" and f["line"] == 1 for f in findings)
    assert "14 nights" in trace.render_markdown(report)
    for gate in ("soundness", "coverage"):
        assert trace.main([str(epic), "--gate", gate]) == 0


def test_valid_asm_stays_unverified_and_unknown_asm_does_not_satisfy_provenance(tmp_path):
    ledger(tmp_path)
    write(tmp_path / "rules.md", f"Limit: 14 nights. [{ASM}]\nDefault: tablet layout. [ASM-booking-999]\n")
    report = trace.check(tmp_path).to_dict()
    assert [f["line"] for f in report.get("unprovenanced_claims", [])] == [2]
    assert report["assumptions"][0]["status"] == "unverified"
    assert report["assumptions"][0]["class"] == "agent"


def test_source_claim_provenance_is_local_and_not_a_neighboring_comment(tmp_path):
    epic, source = tmp_path / "epic", tmp_path / "src"
    ledger(epic)
    write(source / "settings.py", f"# @cw-assumption {ASM}\nMAX_STAY = 14\n\nDEFAULT_DEVICE = 'tablet'\n"
          "# @cw-provenance customer: requirements.md#device\nDEFAULT_WIDTH = 768\n")
    findings = trace.check(epic, source).to_dict().get("unprovenanced_claims", [])
    assert [(f["file"], f["line"]) for f in findings] == [("settings.py", 4)]


def test_structured_rules_require_their_own_provenance(tmp_path):
    ledger(tmp_path)
    write(tmp_path / "models/policy.json", json.dumps({"rules": [
        {"id": "BR-booking-001", "rule": "14 night maximum", "assumption": ASM},
        {"id": "BR-booking-002", "limit": 7},
        {"default": "phone", "provenance": {"type": "customer", "source": "brief.md#device"}},
        {"default": "tablet", "provenance": {}},
    ]}, indent=2))
    findings = trace.check(tmp_path).to_dict().get("unprovenanced_claims", [])
    assert len(findings) == 2
    assert any("7" in f["claim"] for f in findings)
    assert any("tablet" in f["claim"] for f in findings)


def test_stable_rule_blocks_accept_citations_but_not_empty_provenance(tmp_path):
    write(tmp_path / "invariants.md", "### BR-booking-001 — Maximum 14 nights\n"
          "Provenance: customer requirements.md#stay\n\n"
          "### BR-booking-002 — Tablet only\nProvenance: \n")
    findings = trace.check(tmp_path).to_dict().get("unprovenanced_claims", [])
    assert len(findings) == 1 and "Tablet" in findings[0]["claim"]


def test_invalid_ledger_is_visible_and_never_blocks_work(tmp_path):
    ledger(tmp_path, data_test="", **{"class": "human"})
    report = trace.check(tmp_path).to_dict()
    assert report.get("assumption_errors")
    assert trace.main([str(tmp_path), "--gate", "soundness"]) == 0
    write(tmp_path / "assumptions.json", "{broken")
    assert trace.check(tmp_path).to_dict()["assumption_errors"]


def test_init_preserves_the_existing_ledger_and_uses_meta_resolver(tmp_path, monkeypatch):
    # A fake election exercises the real resolver without changing another checkout.
    import artifacts
    import assumptions

    meta = tmp_path / "sidecar/docs"
    resolver = artifacts.Resolver(tmp_path / "target", "example/app", "sidecar", "local", meta)
    monkeypatch.setattr(artifacts.Resolver, "resolve", lambda target: resolver)
    assert assumptions.main(["init", "--repo", str(resolver.target), "--epic", "Booking"]) == 0
    path = meta / "epics/booking/assumptions.json"
    assert json.loads(path.read_text()) == {"assumptions": []}
    ledger(path.parent)
    before = path.read_bytes()
    assert assumptions.main(["init", "--repo", str(resolver.target), "--epic", "Booking"]) == 0
    assert path.read_bytes() == before


def test_human_decision_supersedes_assumption_and_brief_exposes_stale_uses(tmp_path):
    path = ledger(tmp_path)
    result = cli("supersede", tmp_path, ASM, "--source", "decisions.md#stay", "--by", "customer",
                 "--decision", "Long stays are allowed; remove the cap.")
    assert result.returncode == 0, result.stderr
    entry = json.loads(path.read_text())["assumptions"][0]
    assert entry["status"] == "superseded"
    assert entry["superseded_by"]["source"] == "decisions.md#stay"
    result = cli("brief", tmp_path)
    assert result.returncode == 0
    assert "superseded" in result.stdout.lower() and "remove the cap" in result.stdout
    write(tmp_path / "rules.md", f"Limit: 14 nights. [{ASM}]\n")
    assert trace.check(tmp_path).to_dict()["unprovenanced_claims"][0]["reason"] == "superseded assumption"


def test_implementation_brief_marks_assumption_facts_unverified(tmp_path):
    ledger(tmp_path)
    result = cli("brief", tmp_path)
    assert result.returncode == 0, result.stderr
    for text in (ASM, "UNVERIFIED", "14 nights", "settings.py:2", "maximum stay length?"):
        assert text in result.stdout


def test_seed_writes_ledgers_before_backlog_authoring():
    text = (ROOT / ".claude/commands/seed.md").read_text()
    assert "docs/assumptions.md" in text and 'assumptions.py" init' in text
    assert text.index('assumptions.py" init') < text.index("For each issue, define:")


def test_plan_writes_ledger_before_architecture():
    text = (ROOT / ".claude/commands/plan-epic.md").read_text()
    assert "docs/assumptions.md" in text and 'assumptions.py" init' in text


def test_architect_updates_ledger_before_contracts():
    text = (ROOT / ".claude/commands/architect.md").read_text()
    assert "docs/assumptions.md" in text and 'assumptions.py" init' in text
    assert "assumptions.json" in text and "class: agent" in text


def test_implement_includes_unverified_ledger_in_worker_and_review_briefs():
    text = (ROOT / ".claude/commands/implement.md").read_text()
    assert 'assumptions.py" brief' in text and "UNVERIFIED" in text
    assert 'Assumptions=$TICKET_TMP/assumptions.md' in text


def test_close_reviews_ledger_without_gating_on_assumptions():
    text = (ROOT / ".claude/commands/close-epic.md").read_text()
    assert "docs/assumptions.md" in text and "assumptions.json" in text
    assert "superseded" in text and "Assumptions (report-only)" in text


def test_empty_provenance_does_not_borrow_unrelated_following_text(tmp_path):
    write(tmp_path / "rules.md", "Limit: 14 nights.\nProvenance:\n\nSome unrelated notes.\n")
    findings = trace.check(tmp_path).to_dict()["unprovenanced_claims"]
    assert len(findings) == 1 and findings[0]["line"] == 1


def test_epic_ledger_is_read_once(tmp_path, monkeypatch):
    path = ledger(tmp_path)
    original = Path.read_text
    reads = []

    def read(self, *args, **kwargs):
        if self == path:
            reads.append(self)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read)
    assert trace.check(tmp_path).to_dict()["assumptions"][0]["id"] == ASM
    assert len(reads) == 1


def test_self_test_detects_a_silenced_assumption_report(monkeypatch):
    from chief_wiggum import assumptions

    assert trace.self_test() == 0
    monkeypatch.setattr(assumptions, "emit_claims", lambda *a, **kw: [])
    assert trace.self_test() == 1


def test_formal_model_provenance_and_assumption_references_interoperate(tmp_path):
    import formal_models as fm

    ledger(tmp_path)
    fields = [
        {"name": "max_stay", "type": "number", "default": 14,
         "derived_from": [{"type": "assumption", "ref": ASM}]},
        {"name": "device", "type": "string", "default": "phone",
         "derived_from": [{"type": "user_input", "ref": "requirements.md#device"}]},
        {"name": "limit", "type": "number", "default": 7,
         "derived_from": [{"type": "decision", "ref": "adr.md#limit"}]},
        {"name": "missing", "type": "number", "default": 3,
         "derived_from": [{"type": "decision", "ref": ""}]},
        {"name": "structured", "type": "json", "default": {"limit": 7},
         "derived_from": [{"type": "decision", "ref": "adr.md#structured"}]},
    ]
    model = {"entities": [{"name": "Policy", "fields": fields}]}
    assert fm.validate(model) == []
    import jsonschema

    for path in (ROOT / "templates/formal-models").glob("*.json"):
        schema = json.loads(path.read_text())
        if "provenance" in schema.get("$defs", {}):
            jsonschema.validate({"type": "assumption", "ref": ASM}, schema["$defs"]["provenance"])
    write(tmp_path / "models/contracts.json", json.dumps(model))
    findings = trace.check(tmp_path).to_dict()["unprovenanced_claims"]
    assert len(findings) == 1 and "missing" in findings[0]["claim"]


def test_assumption_findings_are_visible_when_the_contract_graph_is_empty(tmp_path):
    write(tmp_path / "rules.md", "Limit: 14 nights.\n")
    report = trace.check(tmp_path)
    assert report.to_dict()["outcome"] == "findings"
    assert report.soundness_ok and report.coverage_ok
    write(tmp_path / "rules.md", "")
    ledger(tmp_path, data_test="")
    assert trace.check(tmp_path).to_dict()["outcome"] == "findings"


def test_llm_review_finds_unlabelled_claims_and_keeps_citations_local(tmp_path):
    import hashlib

    ledger(tmp_path)
    text = ("Bookings are capped at 14 nights.\nMaximum stay: 14 nights.\n"
            f"The interface is designed for a tablet. [{ASM}]\n"
            "The product is called Lodge.\nProvenance: customer naming.md#name\n")
    write(tmp_path / "rules.md", text)
    review = write(tmp_path / "review.json", json.dumps({"files": [{
        "file": "rules.md", "sha256": hashlib.sha256(text.encode()).hexdigest(),
        "claims": [{"line": 1, "end_line": 1}, {"line": 2, "end_line": 2},
                   {"line": 3, "end_line": 3}, {"line": 4, "end_line": 5}],
    }]}))
    report = trace.check(tmp_path, assumption_review_path=review)
    assert [(f["file"], f["line"]) for f in report.unprovenanced_claims] == [
        ("rules.md", 1), ("rules.md", 2)]
    assert "14 nights" in trace.render_markdown(report)
    assert trace.main([str(tmp_path), "--assumption-review", str(review),
                       "--gate", "soundness"]) == 0


def test_llm_review_input_contains_full_prose_without_keyword_filter(tmp_path):
    text = "Welcome to the project.\nBookings are capped at 14 nights.\nIt is called Lodge.\n"
    write(tmp_path / "notes.md", text)
    review_input = tmp_path.parent / (tmp_path.name + "-input.json")
    assert trace.main([str(tmp_path), "--write-assumption-review-input", str(review_input)]) == 0
    request = json.loads(review_input.read_text())
    assert len(request["files"]) == 1
    assert request["files"][0]["file"] == "notes.md"
    assert request["files"][0]["text"] == text
    assert request["files"][0]["sha256"]
    assert "LLM" in request["instructions"]


def test_stale_incomplete_or_invalid_llm_review_is_reported_without_blocking(tmp_path):
    import hashlib

    text = "Bookings are capped at 14 nights.\n"
    write(tmp_path / "rules.md", text)
    review = tmp_path / "review.json"
    valid = {"file": "rules.md", "sha256": hashlib.sha256(text.encode()).hexdigest(),
             "claims": [{"line": 1, "end_line": 1}]}
    for doc in ({"files": []}, {"files": [dict(valid, sha256="stale")]},
                {"files": [dict(valid, claims=[{"line": 0, "end_line": 1}])]},
                {"files": [valid, valid]}, {"files": "bad"}):
        review.write_text(json.dumps(doc))
        report = trace.check(tmp_path, assumption_review_path=review)
        assert any("assumption review" in w.lower() for w in report.warnings)
        assert report.soundness_ok and report.coverage_ok
    review.write_text("{broken")
    assert trace.main([str(tmp_path), "--assumption-review", str(review),
                       "--gate", "soundness"]) == 0


def test_contract_reference_in_test_inventory_is_not_a_rule_declaration(tmp_path):
    write(tmp_path / "integration-tests.md", "- verifies CTR-order-001 via API test\n")
    assert trace.check(tmp_path).unprovenanced_claims == []


def test_embedded_epic_is_not_reported_again_as_source(tmp_path):
    epic = tmp_path / "docs/epics/booking"
    write(epic / "rules.md", "Limit: 14 nights.\n")
    write(epic / "policy.json", '{"limit": 14}')
    findings = trace.check(epic, tmp_path).unprovenanced_claims
    assert len(findings) == 2
    assert all(f["origin"] == "epic" for f in findings)


def test_superseded_decision_history_cannot_be_overwritten(tmp_path):
    path = ledger(tmp_path)
    first = cli("supersede", tmp_path, ASM, "--source", "decisions.md#stay", "--by", "customer",
                "--decision", "Long stays are allowed.")
    assert first.returncode == 0, first.stderr
    before = path.read_bytes()
    second = cli("supersede", tmp_path, ASM, "--source", "decisions.md#other", "--by", "human",
                 "--decision", "Allow only 3 nights.")
    assert second.returncode != 0
    assert path.read_bytes() == before
