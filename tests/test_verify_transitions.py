"""Tests for the state-machine transition-map verifier (verify_transitions.py).

Exercises the deterministic pure logic: entity-name extraction, CamelCase
conversion, Go source scanning for status writes, and the model-vs-code diff
that classifies transitions as covered / missing / undocumented.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import verify_transitions as vt

# --- camel_to_snake ---------------------------------------------------------


def test_camel_to_snake_basic():
    assert vt.camel_to_snake("CheckedIn") == "checked_in"
    assert vt.camel_to_snake("InProgress") == "in_progress"
    assert vt.camel_to_snake("Confirmed") == "confirmed"


def test_camel_to_snake_with_digits_and_acronyms():
    assert vt.camel_to_snake("Status2FA") == "status2_fa"
    assert vt.camel_to_snake("already_snake") == "already_snake"


# --- _extract_entity_name ---------------------------------------------------


def test_extract_entity_name_strips_suffixes():
    assert vt._extract_entity_name("Booking Status State Machine") == "Booking"
    assert vt._extract_entity_name("Order Lifecycle") == "Order"
    assert vt._extract_entity_name("Payment Status") == "Payment"


def test_extract_entity_name_multiword():
    assert vt._extract_entity_name("Support Ticket State Machine") == "SupportTicket"


# --- load_model -------------------------------------------------------------


def _write_model(tmp_path, name="Booking Status State Machine"):
    model = {
        "name": name,
        "states": {
            "pending": {"type": "initial"},
            "confirmed": {"type": "normal"},
            "checked_in": {"type": "terminal"},
        },
        "transitions": [
            {
                "from": "pending",
                "to": "confirmed",
                "event": "confirm",
                "derived_from": [
                    {"type": "ticket", "ref": "#42"},
                    {"type": "observed_fact", "ref": "obs-1"},
                ],
            },
            {"from": "confirmed", "to": "checked_in", "event": "check_in"},
        ],
    }
    path = tmp_path / "model.json"
    path.write_text(json.dumps(model))
    return path


def test_load_model_parses_entity_states_and_tickets(tmp_path):
    path = _write_model(tmp_path)
    entity, transitions, states = vt.load_model(path)

    assert entity == "Booking"
    assert states == {"pending", "confirmed", "checked_in"}
    assert len(transitions) == 2

    first = transitions[0]
    assert first.from_state == "pending"
    assert first.to_state == "confirmed"
    assert first.event == "confirm"
    # Only ticket-typed provenance entries become tickets.
    assert first.tickets == ["#42"]
    assert transitions[1].tickets == []


def test_load_model_falls_back_to_stem_for_missing_name(tmp_path):
    path = tmp_path / "widget.json"
    path.write_text(json.dumps({"states": {"a": {}}, "transitions": []}))
    entity, transitions, states = vt.load_model(path)
    # stem "widget" -> entity "Widget"
    assert entity == "Widget"
    assert transitions == []


# --- scan_go_files ----------------------------------------------------------


def test_scan_go_files_detects_status_assignment(tmp_path):
    (tmp_path / "handler.go").write_text(
        "package main\n"
        "func ConfirmBooking() {\n"
        '    update := bson.M{"$set": bson.M{"status": "confirmed"}}\n'
        "    _ = update\n"
        "}\n"
    )
    matches = vt.scan_go_files(tmp_path)
    targets = {m.target_status for m in matches}
    assert "confirmed" in targets
    m = next(m for m in matches if m.target_status == "confirmed")
    assert m.handler == "ConfirmBooking"
    assert m.file == "handler.go"


def test_scan_go_files_detects_models_status_constant(tmp_path):
    (tmp_path / "svc.go").write_text(
        "package main\n"
        "func CheckIn() {\n"
        "    booking.Status = models.BookingStatusCheckedIn\n"
        "}\n"
    )
    matches = vt.scan_go_files(tmp_path)
    assert any(m.target_status == "checked_in" for m in matches)


def test_scan_go_files_skips_test_files_and_vendor(tmp_path):
    (tmp_path / "x_test.go").write_text(
        'func T() { s := bson.M{"$set": bson.M{"status": "confirmed"}} ; _ = s }\n'
    )
    vendor = tmp_path / "vendor" / "lib"
    vendor.mkdir(parents=True)
    (vendor / "v.go").write_text(
        'func V() { s := bson.M{"$set": bson.M{"status": "confirmed"}} ; _ = s }\n'
    )
    matches = vt.scan_go_files(tmp_path)
    assert matches == []


def test_scan_go_files_ignores_commented_lines(tmp_path):
    (tmp_path / "c.go").write_text(
        "package main\n"
        "func F() {\n"
        '    // status = "confirmed" -- this is a comment\n'
        "}\n"
    )
    matches = vt.scan_go_files(tmp_path)
    assert matches == []


# --- diff_transitions -------------------------------------------------------


def _model_tx(frm, to, event="e", tickets=None):
    return vt.ModelTransition(from_state=frm, to_state=to, event=event, tickets=tickets or [])


def _code(target, file="f.go", line=1, handler="H", guards=None, entity="Booking"):
    return vt.CodeMatch(
        file=file,
        line=line,
        handler=handler,
        target_status=target,
        guard_statuses=guards or [],
        entity=entity,
    )


def test_diff_marks_transition_covered_when_code_matches():
    model = [_model_tx("pending", "confirmed", tickets=["#1"])]
    code = [_code("confirmed", handler="Confirm")]
    states = {"pending", "confirmed"}

    results, undocumented = vt.diff_transitions("Booking", model, code, states)

    assert len(results) == 1
    assert results[0].status == "covered"
    assert results[0].code_locations[0]["handler"] == "Confirm"
    assert undocumented == []


def test_diff_marks_transition_missing_when_no_code():
    model = [_model_tx("pending", "confirmed")]
    results, undocumented = vt.diff_transitions("Booking", model, [], {"pending", "confirmed"})
    assert results[0].status == "missing"
    assert results[0].code_locations == []


def test_diff_reports_undocumented_code_for_known_state():
    # Code writes "cancelled" but no model transition targets it.
    model = [_model_tx("pending", "confirmed")]
    code = [_code("cancelled", handler="Cancel")]
    states = {"pending", "confirmed", "cancelled"}

    results, undocumented = vt.diff_transitions("Booking", model, code, states)

    assert [r.status for r in results] == ["missing"]
    assert len(undocumented) == 1
    assert undocumented[0].to_state == "cancelled"
    assert undocumented[0].code_locations[0]["handler"] == "Cancel"


def test_diff_skips_undocumented_for_unknown_state():
    # A status written in code that isn't part of THIS entity's model is ignored
    # (likely a different entity's status).
    model = [_model_tx("pending", "confirmed")]
    code = [_code("shipped", entity="Parcel")]  # belongs to another entity
    states = {"pending", "confirmed"}

    _results, undocumented = vt.diff_transitions("Booking", model, code, states)
    assert undocumented == []


def test_diff_infers_from_state_from_single_guard():
    model = [_model_tx("pending", "confirmed")]
    code = [_code("cancelled", guards=["confirmed"])]
    states = {"pending", "confirmed", "cancelled"}

    _results, undocumented = vt.diff_transitions("Booking", model, code, states)
    assert undocumented[0].from_state == "confirmed"


def test_diff_ticket_filter_restricts_model_transitions():
    model = [
        _model_tx("a", "b", tickets=["#1"]),
        _model_tx("b", "c", tickets=["#2"]),
    ]
    code = [_code("b", entity="E"), _code("c", entity="E")]
    states = {"a", "b", "c"}

    results, _ = vt.diff_transitions("E", model, code, states, ticket_filter="#1")
    # Only the #1 transition is considered.
    assert len(results) == 1
    assert (results[0].from_state, results[0].to_state) == ("a", "b")


# --- format_text ------------------------------------------------------------


def test_format_text_summary_counts_and_percentage():
    results = [
        vt.TransitionResult("a", "b", "e", ["#1"], "covered",
                            code_locations=[{"file": "f.go", "line": 3, "handler": "H"}]),
        vt.TransitionResult("b", "c", "e", [], "missing"),
    ]
    undocumented = [
        vt.UndocumentedResult("*", "d", code_locations=[{"file": "g.go", "line": 9, "handler": "X"}]),
    ]
    out = vt.format_text("Booking", results, undocumented)

    assert "COVERED (1)" in out
    assert "MISSING (1)" in out
    assert "UNDOCUMENTED (1)" in out
    # 1 covered of 2 total -> 50% coverage
    assert "50% coverage" in out


def test_format_text_zero_transitions_is_safe():
    out = vt.format_text("Empty", [], [])
    assert "0 covered, 0 missing, 0 undocumented" in out
    assert "0% coverage" in out


# --- broken instrument: the verifier could not measure (chief-wiggum#289) ----
#
# This verifier's scanner is Go-only. Pointed at a TypeScript repo, at an empty
# root, or at a model file that does not exist, it produced "0 covered, N
# missing, 0% coverage" and exit 0 — the same report a working instrument
# gives when the code genuinely lacks the transitions. main() had no return
# value at all, so the process could not fail whatever it found.

SCRIPT = Path(__file__).parent.parent / "scripts" / "verify_transitions.py"

_MODEL = {
    "name": "Booking Status State Machine",
    "states": {"pending": {}, "confirmed": {}},
    "transitions": [{"from": "pending", "to": "confirmed", "event": "confirm"}],
}


def _write_sm(tmp_path, data=None, name="state-machines.json"):
    path = tmp_path / name
    path.write_text(json.dumps(data if data is not None else _MODEL))
    return path


def _run(*args):
    return subprocess.run([sys.executable, str(SCRIPT), *args],
                          capture_output=True, text=True)


def _go_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "handler.go").write_text(
        'package main\n\nfunc Confirm(b *Booking) {\n\tb.Status = "confirmed"\n}\n'
    )
    return repo


def test_missing_model_file_is_error_not_a_silent_skip(tmp_path):
    repo = _go_repo(tmp_path)
    result = _run(str(repo), str(tmp_path / "nope.json"), "--format", "json")
    doc = json.loads(result.stdout)
    assert doc["outcome"] == "error"
    assert doc["measured"]["model_files_loaded"] == 0


def test_unparseable_model_is_error_not_a_traceback(tmp_path):
    repo = _go_repo(tmp_path)
    bad = tmp_path / "state-machines.json"
    bad.write_text("{ not json ")
    result = _run(str(repo), str(bad), "--format", "json")
    assert "Traceback" not in result.stderr
    assert json.loads(result.stdout)["outcome"] == "error"


def test_model_with_malformed_transition_is_error_not_a_traceback(tmp_path):
    repo = _go_repo(tmp_path)
    model = _write_sm(tmp_path, {"name": "Booking", "states": {"a": {}},
                                    "transitions": [{"to": "a"}]})
    result = _run(str(repo), str(model), "--format", "json")
    assert "Traceback" not in result.stderr
    assert json.loads(result.stdout)["outcome"] == "error"


def test_no_scannable_source_is_error_not_zero_percent_coverage(tmp_path):
    """The motivating shape: a Go-only scanner pointed at a TypeScript repo
    reports every transition MISSING at 0% coverage — identical to a Go repo
    that genuinely never implements them."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "handler.ts").write_text("export function confirm(b) { b.status = 'confirmed'; }\n")
    model = _write_sm(tmp_path)
    result = _run(str(repo), str(model), "--format", "json")
    doc = json.loads(result.stdout)
    assert doc["outcome"] == "error"
    assert doc["measured"]["source_files_scanned"] == 0


def test_model_with_zero_transitions_is_inapplicable_not_error(tmp_path):
    repo = _go_repo(tmp_path)
    model = _write_sm(tmp_path, {"name": "Empty", "states": {}, "transitions": []})
    doc = json.loads(_run(str(repo), str(model), "--format", "json").stdout)
    assert doc["outcome"] == "inapplicable"


def test_measured_denominator_is_reported_on_a_working_scan(tmp_path):
    repo = _go_repo(tmp_path)
    model = _write_sm(tmp_path)
    doc = json.loads(_run(str(repo), str(model), "--format", "json").stdout)
    assert doc["measured"]["source_files_scanned"] == 1
    assert doc["measured"]["model_files_loaded"] == 1
    assert doc["outcome"] in ("pass", "findings")


def test_missing_transitions_are_findings_not_error(tmp_path):
    """A Go repo that was really scanned and really lacks the transition is
    `findings` — and must NOT be blocked by --gate, which fails only on a
    broken instrument."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "other.go").write_text("package main\n\nfunc Noop() {}\n")
    model = _write_sm(tmp_path)
    result = _run(str(repo), str(model), "--gate", "--format", "json")
    assert result.returncode == 0
    assert json.loads(result.stdout)["outcome"] == "findings"


def test_report_only_exits_0_on_error_but_says_so(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    model = _write_sm(tmp_path)
    result = _run(str(repo), str(model), "--format", "json")
    assert result.returncode == 0
    assert "ERROR" in result.stderr


def test_gate_exits_1_on_a_broken_instrument(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    model = _write_sm(tmp_path)
    result = _run(str(repo), str(model), "--gate", "--format", "json")
    assert result.returncode == 1
    assert "ERROR" in result.stderr


def test_text_output_prints_the_measured_denominator(tmp_path):
    repo = _go_repo(tmp_path)
    model = _write_sm(tmp_path)
    result = _run(str(repo), str(model), "--format", "text")
    assert "1 source file(s) scanned" in result.stdout
    assert "OUTCOME:" in result.stdout


def test_written_transition_map_carries_the_outcome(tmp_path):
    repo = _go_repo(tmp_path)
    model = _write_sm(tmp_path)
    out = tmp_path / "transition-map.json"
    _run(str(repo), str(model), "--output", str(out), "--format", "text")
    doc = json.loads(out.read_text())
    assert doc["outcome"] in ("pass", "findings")
    assert doc["measured"]["source_files_scanned"] == 1


# Synthetic source only: no downstream repository contents belong in these fixtures.
def _assignment_model(tmp_path):
    return _write_sm(tmp_path, {
        "name": "Assignment Lifecycle State Machine",
        "states": {s: {} for s in ("absent", "active", "revoked", "expired")},
        "transitions": [
            {"from": "absent", "to": "active", "event": "create"},
            {"from": "active", "to": "revoked", "event": "revoke"},
            {"from": "active", "to": "expired", "event": "expire"},
        ],
    })


def test_entity_collision_reports_only_the_real_assignment_writers(tmp_path):
    (tmp_path / "writers.go").write_text('''package example
func Unrelated() {
    db.Providers.UpdateOne(ctx, bson.M{}, bson.M{"$set": bson.M{"status": "active"}})
    db.Invites.UpdateOne(ctx, bson.M{}, bson.M{"$set": bson.M{"status": "revoked"}})
}
func Create() {
    row := models.Assignment{Status: "active"}
    db.Assignments.InsertOne(ctx, row)
}
func Revoke() {
    db.Assignments.UpdateOne(ctx,
        bson.D{{Key: "status", Value: "active"}},
        bson.D{{Key: "$set", Value: bson.D{
            {Key: "status", Value: "revoked"},
        }}},
    )
}
func ExpireDue() {
    db.Collection("assignment").UpdateMany(ctx,
        bson.M{"status": "active"},
        bson.M{"$set": bson.M{"status": "expired"}})
}
''')
    doc = json.loads(_run(str(tmp_path), str(_assignment_model(tmp_path)), "--format", "json").stdout)
    rows = doc["entities"][0]["transitions"]
    assert [(r["to"], r["status"], [loc["handler"] for loc in r.get("code_locations", [])])
            for r in rows] == [
        ("active", "covered", ["Create"]),
        ("revoked", "covered", ["Revoke"]),
        ("expired", "covered", ["ExpireDue"]),
    ]


def test_another_entity_or_no_entity_never_covers_a_transition(tmp_path):
    (tmp_path / "writers.go").write_text('''package example
func AssignmentSummary() {
    var a models.Assignment
    db.Providers.UpdateOne(ctx, bson.M{}, bson.M{"$set": bson.M{"status": "active"}})
    update := bson.M{"$set": bson.M{"status": "revoked"}}
    _ = a
    _ = update
}
''')
    doc = json.loads(_run(str(tmp_path), str(_assignment_model(tmp_path)), "--format", "json").stdout)
    assert [r["status"] for r in doc["entities"][0]["transitions"]] == ["missing"] * 3


def test_bson_key_value_reads_and_filters_are_not_writes(tmp_path):
    (tmp_path / "writers.go").write_text('''package example
func Lookup() {
    db.Assignments.FindOne(ctx, bson.D{{Key: "status", Value: "active"}})
}
func Revoke() {
    db.Assignments.UpdateOne(ctx,
        bson.D{{Key: "status", Value: "active"}},
        bson.D{{Key: "$set", Value: bson.D{{Key:
            "status", Value:
            "revoked"}}}})
}
''')
    doc = json.loads(_run(str(tmp_path), str(_assignment_model(tmp_path)), "--format", "json").stdout)
    rows = doc["entities"][0]["transitions"]
    assert [r["status"] for r in rows] == ["missing", "covered", "missing"]
    assert rows[1]["code_locations"][0]["handler"] == "Revoke"


def test_go_model_constants_and_typed_attribute_writes_match_only_their_entity(tmp_path):
    (tmp_path / "writers.go").write_text('''package example
func Write(a *models.Assignment, p *models.Provider) {
    p.Status = models.ProviderStatusActive
    a.Status = "revoked"
    a.Status = models.AssignmentStatusExpired
}
''')
    doc = json.loads(_run(str(tmp_path), str(_assignment_model(tmp_path)), "--format", "json").stdout)
    assert [r["status"] for r in doc["entities"][0]["transitions"]] == ["missing", "covered", "covered"]


def _machines(tmp_path):
    return _write_sm(tmp_path, {"machines": [
        {"id": "task", "name": "Task", "storage": "tasks.state (persisted)",
         "states": [{"id": s} for s in ("ready", "doing", "done")],
         "transitions": [
             {"id": "SM-TASK-1", "from": ["ready"], "to": "doing", "trigger": "claim",
              "test": "tests/machines.rs::claim_works"},
             {"id": "SM-TASK-2", "from": ["ready", "doing"], "to": "done", "event": "finish",
              "test": "tests/machines.rs::finish_works"}]},
        {"id": "delivery", "name": "Delivery", "storage": "outbox.phase",
         "states": ["ready", "doing"],
         "transitions": [
             {"id": "SM-DLV-1", "from": "ready", "to": "doing", "event": "take",
              "test": "tests/missing.rs::take_works"}]},
    ]})


def test_machines_load_every_transition_by_id_and_report_named_tests(tmp_path):
    model = _machines(tmp_path)
    (tmp_path / "engine.rs").write_text('''fn claim() {
    db.execute(r#"UPDATE tasks SET state = 'doing' WHERE state = 'ready'"#, []);
}
fn finish() {
    db.execute("UPDATE tasks SET state='done' WHERE state='doing'", []);
}
fn take() {
    db.execute("UPDATE outbox SET phase='doing' WHERE phase='ready'", []);
}
''')
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/machines.rs").write_text('''#[test]
fn claim_works() {}
// fn finish_works() {}
const NAME: &str = "fn finish_works() {}";
fn finish_works_extra() {}
''')
    doc = json.loads(_run(str(tmp_path), str(model), "--format", "json").stdout)
    assert doc["measured"]["model_transitions"] == 3
    assert doc["measured"]["source_files_scanned"] == 1
    assert [e["name"] for e in doc["entities"]] == ["Task", "Delivery"]
    rows = {r["id"]: r for e in doc["entities"] for r in e["transitions"]}
    assert set(rows) == {"SM-TASK-1", "SM-TASK-2", "SM-DLV-1"}
    assert all(r["status"] == "covered" for r in rows.values())
    assert rows["SM-TASK-2"]["from"] == ["ready", "doing"]
    assert rows["SM-TASK-1"]["test_status"] == "present"
    assert rows["SM-TASK-2"]["test_status"] == "missing"
    assert rows["SM-DLV-1"]["test_status"] == "missing"
    assert doc["outcome"] == "findings"
    text = _run(str(tmp_path), str(model)).stdout
    assert "SM-TASK-1" in text and "claim_works" in text and "present" in text
    assert "finish_works" in text and "missing" in text


def test_rust_sql_checks_storage_column_and_reports_undeclared_edges(tmp_path):
    model = _machines(tmp_path)
    (tmp_path / "engine.rs").write_text('''fn write() {
    db.execute(r###"UPDATE outbox SET phase='doing' WHERE phase='ready'"###, []);
    db.execute("UPDATE tasks SET phase='doing' WHERE phase='ready'", []);
    db.execute("UPDATE tasks SET state='doing' WHERE state='done'", []);
    db.execute("UPDATE tasks SET state='surprise' WHERE state='ready'", []);
    db.execute("UPDATE tasks SET state=?1 WHERE id=?2", params![unknown, id]);
    // db.execute("UPDATE tasks SET state='done'", []);
}
''')
    doc = json.loads(_run(str(tmp_path), str(model), "--format", "json").stdout)
    entities = {e["name"]: e for e in doc["entities"]}
    assert [r["status"] for r in entities["Task"]["transitions"]] == ["missing", "missing"]
    assert entities["Delivery"]["transitions"][0]["status"] == "covered"
    undoc = entities["Task"]["undocumented"]
    assert {(u["from"], u["to"]) for u in undoc} == {
        ("done", "doing"), ("ready", "surprise"), ("*", "*")}


def test_rust_sql_resolves_bound_parameters_and_helper_call_arguments(tmp_path):
    model = _machines(tmp_path)
    (tmp_path / "engine.rs").write_text('''fn set_task_state_in(db: &Db, id: &str, from: &str, to: &str) {
    db.execute("UPDATE tasks SET state=?1 WHERE id=?2 AND state=?3", params![to, id, from]);
}
fn claim(db: &Db, id: &str) {
    set_task_state_in(db, id, "ready", "doing");
}
fn finish(db: &Db, id: &str) {
    db.execute(r#"UPDATE tasks SET state=$1 WHERE state=$2 AND id=$3"#,
        params!["done", "doing", id]);
}
''')
    doc = json.loads(_run(str(tmp_path), str(model), "--format", "json").stdout)
    task = doc["entities"][0]
    assert [r["status"] for r in task["transitions"]] == ["covered", "covered"]
    assert not task.get("undocumented")
    assert task["transitions"][0]["code_locations"][0]["handler"] == "set_task_state_in"


def test_sql_in_go_raw_strings_is_checked_too(tmp_path):
    model = _machines(tmp_path)
    (tmp_path / "engine.go").write_text('''package example
func Claim() {
    db.Exec(`UPDATE tasks SET state='doing' WHERE state='ready'`)
}
func Seed() {
    db.Exec("UPDATE tasks SET state='undeclared' WHERE state='ready'")
}
''')
    doc = json.loads(_run(str(tmp_path), str(model), "--format", "json").stdout)
    task = doc["entities"][0]
    assert task["transitions"][0]["status"] == "covered"
    assert task["undocumented"][0]["to"] == "undeclared"


def test_malformed_machine_array_is_an_instrument_error(tmp_path):
    (tmp_path / "engine.rs").write_text("fn noop() {}")
    for data in (
        {"machines": {}},
        {"machines": [None]},
        {"machines": [{"name": "Task", "states": [None], "transitions": []}]},
        {"machines": [{"name": "Task", "states": ["ready"], "transitions": [
            {"id": "same", "from": "ready", "to": "ready"},
            {"id": "same", "from": "ready", "to": "ready"}]}]},
    ):
        model = _write_sm(tmp_path, data)
        result = _run(str(tmp_path), str(model), "--format", "json", "--gate")
        assert "Traceback" not in result.stderr
        assert result.returncode == 1
        assert json.loads(result.stdout)["outcome"] == "error"


def test_generated_machine_report_validates_against_transition_map_schema(tmp_path):
    import jsonschema

    model = _machines(tmp_path)
    (tmp_path / "engine.rs").write_text('''fn claim() {
    db.execute("UPDATE tasks SET state='doing' WHERE state='ready'", []);
}
''')
    doc = json.loads(_run(str(tmp_path), str(model), "--format", "json").stdout)
    assert doc["summary"]["total_model_transitions"] == 3
    schema = SCRIPT.parent.parent / "templates/formal-models/transition-map-schema.json"
    jsonschema.validate(doc, json.loads(schema.read_text()))


def test_sqlx_bind_arguments_preserve_the_compare_and_set_source(tmp_path):
    model = _machines(tmp_path)
    (tmp_path / "engine.rs").write_text('''async fn wrong_source() {
    sqlx::query("UPDATE tasks SET state=$1 WHERE id=$2 AND state=$3")
        .bind("doing").bind(id).bind("done").execute(db).await;
}
''')
    doc = json.loads(_run(str(tmp_path), str(model), "--format", "json").stdout)
    task = doc["entities"][0]
    assert task["transitions"][0]["status"] == "missing"
    assert [(u["from"], u["to"]) for u in task["undocumented"]] == [("done", "doing")]


def test_inline_rust_test_module_is_not_production_evidence(tmp_path):
    model = _machines(tmp_path)
    (tmp_path / "engine.rs").write_text('''fn production() {}
#[cfg(test)]
mod tests {
    const LABEL: &str = "fixture seed helper";
    fn seed() {
        db.execute("UPDATE tasks SET state='doing' WHERE state='ready'", []);
    }
    #[test]
    fn uses_seed() { seed(); }
}
''')
    doc = json.loads(_run(str(tmp_path), str(model), "--format", "json").stdout)
    assert doc["entities"][0]["transitions"][0]["status"] == "missing"
    assert doc["measured"]["code_matches"] == 0


def test_sql_comments_do_not_create_transition_evidence(tmp_path):
    model = _machines(tmp_path)
    (tmp_path / "engine.rs").write_text('''fn read() {
    db.execute(r#"/* UPDATE tasks SET state='doing' WHERE state='ready'; */
        SELECT 1; -- UPDATE tasks SET state='done' WHERE state='doing';
        "#, []);
}
''')
    doc = json.loads(_run(str(tmp_path), str(model), "--format", "json").stdout)
    assert doc["measured"]["code_matches"] == 0
    assert [r["status"] for r in doc["entities"][0]["transitions"]] == ["missing", "missing"]


def test_sql_insert_maps_the_initial_transition_and_unknown_initial_state(tmp_path):
    model = _write_sm(tmp_path, {"machines": [{
        "name": "Task", "storage": "tasks.state", "states": ["ready"],
        "transitions": [{"id": "SM-TASK-1", "from": ["[*]"], "to": "ready"}],
    }]})
    (tmp_path / "engine.rs").write_text('''fn create() {
    db.execute("INSERT INTO tasks (id, state) VALUES (?1, ?2)", params![id, "ready"]);
    db.execute("INSERT INTO tasks (state, id) VALUES ('surprise', ?1)", params![id]);
}
''')
    doc = json.loads(_run(str(tmp_path), str(model), "--format", "json").stdout)
    task = doc["entities"][0]
    assert task["transitions"][0]["status"] == "covered"
    assert [(u["from"], u["to"]) for u in task["undocumented"]] == [("[*]", "surprise")]


def test_nested_rust_comments_do_not_create_transition_evidence(tmp_path):
    model = _machines(tmp_path)
    (tmp_path / "engine.rs").write_text('''/* outer comment
    /* inner comment */
    fn seed() { db.execute("UPDATE tasks SET state='doing' WHERE state='ready'", []); }
*/
fn production() {}
''')
    doc = json.loads(_run(str(tmp_path), str(model), "--format", "json").stdout)
    assert doc["measured"]["code_matches"] == 0


def test_a_named_rust_test_requires_a_test_definition(tmp_path):
    model = _machines(tmp_path)
    (tmp_path / "engine.rs").write_text("fn production() {}")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/machines.rs").write_text("fn claim_works() {}\n")
    doc = json.loads(_run(str(tmp_path), str(model), "--format", "json").stdout)
    assert doc["entities"][0]["transitions"][0]["test_status"] == "missing"


def test_anonymous_sql_parameters_and_in_guards_keep_each_source_edge(tmp_path):
    model = _machines(tmp_path)
    (tmp_path / "engine.rs").write_text('''async fn claim() {
    sqlx::query("UPDATE tasks SET state=? WHERE state IN (?, ?)")
        .bind("doing").bind("ready").bind("done").execute(db).await;
}
''')
    doc = json.loads(_run(str(tmp_path), str(model), "--format", "json").stdout)
    task = doc["entities"][0]
    assert task["transitions"][0]["status"] == "covered"
    assert [(u["from"], u["to"]) for u in task["undocumented"]] == [("done", "doing")]


def test_sql_expressions_do_not_cover_a_literal_prefix_state(tmp_path):
    model = _machines(tmp_path)
    (tmp_path / "engine.rs").write_text('''fn claim() {
    db.execute("UPDATE tasks SET state='doing' || '_suffix' WHERE state='ready'", []);
}
''')
    doc = json.loads(_run(str(tmp_path), str(model), "--format", "json").stdout)
    task = doc["entities"][0]
    assert task["transitions"][0]["status"] == "missing"
    assert [(u["from"], u["to"]) for u in task["undocumented"]] == [("ready", "*")]


def test_sql_insert_expressions_do_not_hide_a_later_state_column(tmp_path):
    model = _write_sm(tmp_path, {"machines": [{
        "name": "Task", "storage": "tasks.state", "states": ["ready"],
        "transitions": [{"id": "SM-TASK-1", "from": ["[*]"], "to": "ready"}],
    }]})
    (tmp_path / "engine.rs").write_text('''fn create() {
    db.execute("INSERT INTO tasks (id, created_at, state) VALUES (?1, datetime('now'), 'ready')", params![id]);
}
''')
    doc = json.loads(_run(str(tmp_path), str(model), "--format", "json").stdout)
    assert doc["entities"][0]["transitions"][0]["status"] == "covered"


def test_machine_metadata_columns_are_not_treated_as_state_columns(tmp_path):
    model = _write_sm(tmp_path, {"machines": [{
        "name": "Task", "storage": "tasks.state, tasks.state_at (timestamp)",
        "states": ["ready", "doing"],
        "transitions": [{"id": "SM-TASK-1", "from": "ready", "to": "doing"}],
    }]})
    (tmp_path / "engine.rs").write_text('''fn claim() {
    db.execute("UPDATE tasks SET state='doing', state_at='2099-01-01' WHERE state='ready'", []);
}
''')
    doc = json.loads(_run(str(tmp_path), str(model), "--format", "json").stdout)
    task = doc["entities"][0]
    assert task["transitions"][0]["status"] == "covered"
    assert not task.get("undocumented")


def test_type_mentions_in_comments_and_strings_cannot_change_the_write_entity(tmp_path):
    (tmp_path / "writers.go").write_text('''package example
func Write(a *models.Provider) {
    // a *models.Assignment is only a comment.
    note := "a models.Assignment is only text"
    a.Status = "active"
    _ = note
}
''')
    doc = json.loads(_run(str(tmp_path), str(_assignment_model(tmp_path)), "--format", "json").stdout)
    assert [r["status"] for r in doc["entities"][0]["transitions"]] == ["missing"] * 3
