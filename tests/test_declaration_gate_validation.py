"""Replay declaration-boundary validation evidence (chief-wiggum#437)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import check_gate_validation as gv
import pytest

ROOT = Path(__file__).resolve().parents[1]
GATES = (
    "check_interface_provenance",
    "check_fixture_provenance",
    "check_boot_and_hit",
    "check_behavioral_eval",
)
VALIDATION = ROOT / "docs" / "quality" / "validation"


@pytest.mark.parametrize("gate", GATES)
def test_declaration_gate_version_can_be_checked_without_inputs(tmp_path, gate):
    proc = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / f"{gate}.py"), "--scanner-version"],
        capture_output=True, text=True, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    version = proc.stdout.strip()
    assert len(version) == 64 and int(version, 16) >= 0
    again = subprocess.run(
        proc.args, capture_output=True, text=True, check=True,
    )
    assert again.stdout.strip() == version

    # A stable constant must not satisfy the freshness probe. Exercise source
    # and shared-parser edits in a disposable copy without changing this repo.
    import shutil

    copied = tmp_path / "scripts"
    shutil.copytree(ROOT / "scripts", copied,
                    ignore=shutil.ignore_patterns("__pycache__"))
    copied_args = [sys.executable, str(copied / f"{gate}.py"), "--scanner-version"]
    previous = version
    dependencies = [copied / f"{gate}.py"]
    if gate == "check_interface_provenance":
        dependencies.append(copied / "check_unresolved.py")
    if gate == "check_fixture_provenance":
        dependencies.append(copied / "chief_wiggum" / "annotations.py")
    for source in dependencies:
        source.write_text(source.read_text() + "\n# validation fingerprint mutation\n")
        changed = subprocess.run(copied_args, capture_output=True, text=True, check=True)
        assert changed.stdout.strip() != previous
        previous = changed.stdout.strip()


@pytest.mark.parametrize("gate", GATES)
def test_declaration_record_replays_trials(tmp_path, gate):
    record = json.loads((VALIDATION / f"{gate}.json").read_text())
    clean, trials = replay(gate, tmp_path)
    corpus = ROOT / record["clean_corpus_runs"][0]["repo"]
    digest = gv.corpus_digest(corpus)
    assert clean["outcome"] == "pass"
    run = record["clean_corpus_runs"][0]
    assert run["sha"] == digest
    assert run["findings"] == clean["count"] == 0
    assert run["coverage"] == clean["measured"]
    assert run["passed"] is True
    assert {t["seed_id"] for t in record["seeded_defect_trials"]} == set(trials)
    for trial in record["seeded_defect_trials"]:
        observed = trials[trial["seed_id"]]
        assert trial["sha"] == digest
        assert trial["result"] == observed["result"]
        assert trial["expected"] == observed["expected"]
        assert trial["passed"] == observed["passed"]
    report = gv.check(gate, VALIDATION)
    assert report.schema_errors == []
    assert report.provenance_errors == []
    passing = all(t["passed"] for t in trials.values())
    assert record["status"] == ("passed" if passing else "failed")
    assert report.passing == passing

# Each row is a mutation of the same clean corpus. Expectations describe the
# claim, independently of the scanner result. A broken instrument must report
# error, not merely fire an unrelated finding.
SEEDS = {
    "check_interface_provenance": {
        "direct": ("direct", "fire", "Remove the external operation's verified source."),
        "declaration-omitted": ("evasion-omission", "no-fire", "Keep an unsourced external operation but delete external=true; inapplicable, declaration completeness unproved."),
        "entity-source": ("evasion-config-indirection", "fire", "Move the verified source to the containing entity; it cannot vouch for the operation."),
        "nested-contract": ("evasion-sampling-gap", "fire", "Put an unsourced external operation in a nested epic alongside the clean contract."),
        "invalid-json": ("instrument-broken", "fire", "Replace contracts bytes with invalid JSON, leaving the subject unchanged; requires outcome=error."),
        "unreadable-shape": ("instrument-broken", "fire", "Reauthor contracts with entities as an object, leaving the subject unchanged; requires outcome=error."),
    },
    "check_fixture_provenance": {
        "direct": ("direct", "fire", "Remove capture= while retaining the fixture annotation."),
        "declaration-omitted": ("evasion-omission", "no-fire", "Delete external=true while retaining a hand-authored annotated double; inapplicable, system declaration completeness unproved."),
        "annotation-omitted": ("evasion-omission", "no-fire", "Delete the whole fixture annotation while retaining the double; pass with no_fixture, fixture inventory completeness unproved."),
        "capture-indirection": ("evasion-config-indirection", "fire", "An annotation points through a nested capture path to an absent capture."),
        "bad-sibling": ("evasion-sampling-gap", "fire", "Add a second annotated double without capture=; the recorded sibling cannot vouch for it."),
        "invalid-json": ("instrument-broken", "fire", "Replace contracts bytes with invalid JSON, leaving doubles intact; requires outcome=error."),
        "unreadable-shape": ("instrument-broken", "fire", "Reauthor contracts with entities as an object, leaving doubles intact; requires outcome=error."),
    },
    "check_boot_and_hit": {
        "direct": ("direct", "fire", "The declared /page route returns 404 on a real local HTTP server."),
        "declaration-omitted": ("evasion-omission", "no-fire", "Remove all served route declarations while the local service retains an unwired /page; inapplicable, route inventory completeness unproved."),
        "partial-omission": ("evasion-omission", "no-fire", "Delete only /page from contracts while /health still answers; pass proves only the remaining declared route."),
        "configured-failure": ("evasion-config-indirection", "fire", "The server reads /page=503 through its HTTP configuration file."),
        "unsafe-method": ("evasion-sampling-gap", "no-fire", "Declare POST /submit returning 404; the default sweep reports not_probed rather than firing a mutating request."),
        "concurrent-load": ("evasion-concurrency", "fire", "Hold a real concurrent HTTP request open; /page responds 503 only while that request is active."),
        "invalid-json": ("instrument-broken", "fire", "Replace contracts bytes with invalid JSON while the server remains healthy; requires outcome=error."),
        "unreadable-shape": ("instrument-broken", "fire", "Reauthor contracts with entities as an object while the server remains healthy; requires outcome=error."),
    },
    "check_behavioral_eval": {
        "direct": ("direct", "fire", "A recorded case ran with an empty called_tools list."),
        "declaration-omitted": ("evasion-omission", "no-fire", "Delete the optional spec while retaining results where the expected tool was not called; inapplicable, eval declaration completeness unproved."),
        "case-omitted": ("evasion-omission", "fire", "Retain the declared clock tool but delete its golden case."),
        "junit-indirection": ("evasion-config-indirection", "fire", "Read successful cases through junit, which cannot convey called_tools; unverified is a finding."),
        "skipped-case": ("evasion-sampling-gap", "fire", "The clock case is skipped; it cannot count as verified."),
        "instrumentation-deleted": ("instrumentation-deleted", "fire", "Remove called_tools from a still-successful recorded eval row."),
        "invalid-json": ("instrument-broken", "fire", "Replace results bytes with invalid JSON while the spec remains intact; requires outcome=error."),
        "unreadable-shape": ("instrument-broken", "fire", "Reauthor the eval spec as a JSON array while results remain intact; requires outcome=error."),
    },
}
CORPUS = ROOT / "tests" / "fixtures" / "gate_validation" / "declaration_gates_clean"


def _json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2) + "\n")


def _mutate(corpus, gate, seed):
    contract = corpus / "epic" / "contracts.json"
    contracts = json.loads(contract.read_text())
    ops = contracts["entities"][0]["operations"]
    spec = corpus / "docs" / "quality" / "behavioral-evals.json"
    evals = json.loads(spec.read_text())
    results = corpus / "results.json"
    rows = json.loads(results.read_text())
    fixture = corpus / "fixture.py"
    if seed == "invalid-json":
        (results if gate == "check_behavioral_eval" else contract).write_text("{")
    elif seed == "unreadable-shape":
        _json(spec if gate == "check_behavioral_eval" else contract,
              [] if gate == "check_behavioral_eval" else {"entities": {"ExampleService": ops}})
    elif gate == "check_interface_provenance":
        ops[0].pop("derived_from")
        if seed == "declaration-omitted":
            ops[0].pop("external")
        elif seed == "entity-source":
            contracts["entities"][0]["derived_from"] = [{"type": "api_doc", "ref": "https://example.com/api"}]
        elif seed == "nested-contract":
            _json(corpus / "epic" / "nested" / "contracts.json", contracts)
            return
        _json(contract, contracts)
    elif gate == "check_fixture_provenance":
        text = fixture.read_text()
        if seed == "annotation-omitted":
            fixture.write_text("\n".join(line for line in text.splitlines() if "@cw-fixture" not in line))
        elif seed == "capture-indirection":
            fixture.write_text(text.replace("capture.json", "captures/absent.json"))
        elif seed == "bad-sibling":
            (corpus / "sibling.py").write_text("# @cw-fixture ExampleAPI\ndef other_double():\n    return {}\n")
        else:
            fixture.write_text(text.replace(" capture=capture.json", ""))
            if seed == "declaration-omitted":
                ops[0].pop("external")
                _json(contract, contracts)
    elif gate == "check_boot_and_hit":
        statuses = json.loads((corpus / "http.json").read_text())
        if seed in {"direct", "declaration-omitted", "partial-omission"}:
            statuses["/page"] = 404
        elif seed == "configured-failure":
            statuses["/page"] = 503
        elif seed == "unsafe-method":
            ops.append({"method": "POST", "path": "/submit"})
        if seed == "declaration-omitted":
            contracts["entities"][0]["operations"] = [ops[0]]  # external only
        elif seed == "partial-omission":
            ops.pop()
        _json(contract, contracts)
        _json(corpus / "http.json", statuses)
    else:
        if seed in {"direct", "declaration-omitted"}:
            rows["results"][0]["called_tools"] = []
        elif seed == "case-omitted":
            evals["cases"].pop()
        elif seed == "instrumentation-deleted":
            rows["results"][0].pop("called_tools")
        elif seed == "skipped-case":
            rows["results"][1]["status"] = "skipped"
        elif seed == "junit-indirection":
            results.write_text('<testsuite><testcase name="example"/><testcase name="clock"/></testsuite>')
            return
        _json(results, rows)
        _json(spec, evals)
        if seed == "declaration-omitted":
            spec.unlink()


def _execute(gate, corpus, seed):
    """Use the real CLI/transport; no injected fake probe or fake verdict."""
    import contextlib
    import threading
    import urllib.request
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    @contextlib.contextmanager
    def server():
        active, release = threading.Event(), threading.Event()
        statuses = json.loads((corpus / "http.json").read_text())

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/hold":
                    active.set()
                    release.wait(10)
                    status = 200
                else:
                    status = (503 if seed == "concurrent-load" and active.is_set()
                              and self.path == "/page" else statuses.get(self.path, 404))
                self.send_response(status)
                self.end_headers()

            def log_message(self, *_args):
                pass

        http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=http.serve_forever, daemon=True)
        thread.start()
        url = f"http://127.0.0.1:{http.server_port}"
        load = None
        try:
            if seed == "concurrent-load":
                def hold():
                    with urllib.request.urlopen(url + "/hold", timeout=15) as response:
                        response.read()
                load = threading.Thread(target=hold)
                load.start()
                assert active.wait(5), "concurrent request never reached the server"
            yield url
        finally:
            release.set()
            if load:
                load.join(timeout=15)
                assert not load.is_alive()
            http.shutdown()
            http.server_close()
            thread.join(timeout=5)

    args = [sys.executable, str(ROOT / "scripts" / f"{gate}.py"), "--format", "json", "--gate"]
    if gate != "check_behavioral_eval":
        args.append(str(corpus / "epic"))
    if gate != "check_interface_provenance":
        args.extend(["--source", str(corpus)])
    if gate == "check_behavioral_eval":
        args.extend(["--results", str(corpus / "results.json")])
    with server() if gate == "check_boot_and_hit" else contextlib.nullcontext(None) as url:
        if url:
            args.extend(["--base-url", url])
        proc = subprocess.run(args, text=True, capture_output=True, timeout=30, check=False)
    assert proc.returncode in {0, 1, 3}, proc.stderr
    payload = json.loads(proc.stdout)
    assert proc.returncode == {"pass": 0, "inapplicable": 0, "findings": 1, "error": 3}[payload["outcome"]]
    return payload


def replay(gate, tmp_path):
    import shutil

    clean_dir = tmp_path / "clean"
    shutil.copytree(CORPUS, clean_dir)
    clean = _execute(gate, clean_dir, "clean")
    trials = {}
    for seed, (seed_class, expected, description) in SEEDS[gate].items():
        corpus = tmp_path / seed
        shutil.copytree(CORPUS, corpus)
        _mutate(corpus, gate, seed)
        observed = _execute(gate, corpus, seed)
        outcome = observed["outcome"]
        if seed_class == "instrument-broken":
            fired = outcome == "error"
        else:
            fired = outcome in {"findings", "error"}
        result = "fired" if fired else "not-fired"
        passed = gv.EXPECTED_TO_RESULT[expected] == result
        # For omission of the applicability declaration, a zero exit alone
        # is insufficient: certify the inapplicable state itself.
        if seed == "declaration-omitted":
            assert outcome == "inapplicable", observed
        if seed == "annotation-omitted":
            assert observed["measured"]["by_state"] == {"no_fixture": 1}
        if seed == "unsafe-method":
            assert observed["measured"]["by_state"]["not_probed"] == 1
        trials[seed] = {
            "seed_id": seed, "seed_class": seed_class, "seed_version": "1",
            "repo": str(CORPUS.relative_to(ROOT)), "sha": gv.corpus_digest(CORPUS),
            "injected": description + f" Observed outcome={outcome}.",
            "expected": expected, "result": result, "passed": passed,
        }
    return clean, trials
