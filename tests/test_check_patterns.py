"""Tests for scripts/check_patterns.py."""

import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

import check_patterns  # noqa: E402
from chief_wiggum import trace_ids  # noqa: E402

ERRORS = check_patterns.ERROR


def _errors(findings):
    return [f for f in findings if f.severity == check_patterns.ERROR]


def _write(tmp_path, registry, manifests=None):
    """Materialize a fake registry + manifests under tmp_path/patterns."""
    pdir = tmp_path / "patterns"
    pdir.mkdir(exist_ok=True)
    (pdir / "registry.json").write_text(json.dumps(registry))
    for pid, manifest in (manifests or {}).items():
        d = pdir / pid
        d.mkdir(exist_ok=True)
        (d / "manifest.json").write_text(json.dumps(manifest))
        (d / "pattern.md").write_text(f"# {pid}\n")
    return pdir / "registry.json"


def _specified(pid, **extra):
    entry = {"id": pid, "status": "specified",
             "invariants": "INV-XYZ-001",
             "spec": f"patterns/{pid}/pattern.md",
             "manifest": f"patterns/{pid}/manifest.json"}
    entry.update(extra)
    return entry


def _manifest(pid, cluster=None, **extra):
    # success_metrics is part of the bar for `specified` (#234) — default it so
    # fixtures exercise their own concern, not the metrics lint.
    m = {"id": pid, "title": pid,
         "success_metrics": {"metrics": [{"id": "m1", "goal": "down", "desc": "d"}]}}
    if cluster is not None:
        m["invariants"] = {"cluster": cluster}
    m.update(extra)
    return m


GOOD_INV = {"id": "INV-XYZ-001", "statement": "must stay true"}


# --- the real registry must pass -------------------------------------------

def test_real_registry_has_no_errors():
    """The shipped registry satisfies the invariant-cluster model."""
    findings = check_patterns.validate()
    assert _errors(findings) == [], "\n".join(str(f) for f in _errors(findings))


def test_cli_exit_zero_on_real_registry():
    proc = subprocess.run(
        [sys.executable, str(SCRIPTS / "check_patterns.py")],
        capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr


# --- #289: fail-closed — machine applicability/outcome/measured, and a real
# registry<->patterns/ bijection check (an empty-but-"valid" registry is not
# the same as a genuinely clean one; a manifest dir the registry doesn't know
# about must not be invisible) ------------------------------------------------

def test_real_registry_report_is_applicable_and_passes():
    report = check_patterns.validate_report()
    assert report.applicability == "applicable"
    assert report.outcome == "pass"
    assert report.measured["specified_patterns"] > 0
    assert report.measured["pattern_dirs_scanned"] > 0


def test_bijection_flags_pattern_dir_missing_from_registry(tmp_path):
    """A directory with its own manifest.json that the registry doesn't
    mention (neither `patterns[]` nor `candidates[]`) must be a visible
    ERROR finding — before #289 an empty-but-valid registry printed
    'registry OK' and never even looked at `patterns/`."""
    reg = {"patterns": [], "candidates": []}
    path = _write(tmp_path, reg, {"orphan": _manifest("orphan", cluster=[GOOD_INV])})
    findings = check_patterns.validate(path)
    errs = _errors(findings)
    assert any("orphan" in e.where and "not listed in registry" in e.message for e in errs), errs
    report = check_patterns.validate_report(path)
    assert report.applicability == "applicable"
    assert report.outcome == "findings"
    assert report.measured["pattern_dirs_scanned"] == 1


def test_empty_registry_and_no_pattern_dirs_report_inapplicable(tmp_path):
    reg = {"patterns": [], "candidates": []}
    path = _write(tmp_path, reg, {})
    report = check_patterns.validate_report(path)
    assert report.applicability == "inapplicable"
    assert report.outcome == "inapplicable"
    assert report.findings == []
    assert report.measured == {
        "specified_patterns": 0, "candidate_patterns": 0, "pattern_dirs_scanned": 0,
    }


def test_registry_bijection_holds_when_every_dir_is_registered(tmp_path):
    reg = {"patterns": [_specified("foo")], "candidates": []}
    path = _write(tmp_path, reg, {"foo": _manifest("foo", cluster=[GOOD_INV])})
    report = check_patterns.validate_report(path)
    assert _errors(report.findings) == []
    assert report.applicability == "applicable"
    assert report.outcome == "pass"
    assert report.measured["pattern_dirs_scanned"] == 1


def test_top_level_json_array_registry_is_error_not_a_crash(tmp_path):
    """#289: a registry.json whose root is a JSON array (not an object) used
    to raise an uncaught AttributeError on `reg.get(...)` — a swallowed
    parse failure worse than silence. It must become a loud, structured
    `error` outcome instead."""
    pdir = tmp_path / "patterns"
    pdir.mkdir()
    reg_path = pdir / "registry.json"
    reg_path.write_text(json.dumps(["not", "an", "object"]))
    report = check_patterns.validate_report(reg_path)
    assert report.applicability == "error"
    assert report.outcome == "error"
    assert _errors(report.findings), report.findings


# --- the bar for `specified` ------------------------------------------------

def test_specified_without_cluster_is_error(tmp_path):
    reg = {"patterns": [_specified("foo")], "candidates": []}
    path = _write(tmp_path, reg, {"foo": _manifest("foo")})  # no cluster
    errs = _errors(check_patterns.validate(path))
    assert any("non-empty invariant cluster" in e.message for e in errs)


def test_specified_with_cluster_passes(tmp_path):
    reg = {"patterns": [_specified("foo")], "candidates": []}
    path = _write(tmp_path, reg, {"foo": _manifest("foo", cluster=[GOOD_INV])})
    assert _errors(check_patterns.validate(path)) == []


# --- cluster entry validation ----------------------------------------------

def test_malformed_invariant_id_is_error(tmp_path):
    reg = {"patterns": [_specified("foo")], "candidates": []}
    bad = [{"id": "inv-lowercase-1", "statement": "x"}]
    path = _write(tmp_path, reg, {"foo": _manifest("foo", cluster=bad)})
    assert any("malformed invariant id" in e.message for e in _errors(check_patterns.validate(path)))


def test_duplicate_invariant_id_is_error(tmp_path):
    reg = {"patterns": [_specified("foo")], "candidates": []}
    dup = [dict(GOOD_INV), dict(GOOD_INV)]
    path = _write(tmp_path, reg, {"foo": _manifest("foo", cluster=dup)})
    assert any("duplicate invariant id" in e.message for e in _errors(check_patterns.validate(path)))


def test_missing_statement_is_error(tmp_path):
    reg = {"patterns": [_specified("foo")], "candidates": []}
    path = _write(tmp_path, reg, {"foo": _manifest("foo", cluster=[{"id": "INV-XYZ-001"}])})
    assert any("missing `statement`" in e.message for e in _errors(check_patterns.validate(path)))


def test_realized_as_is_optional(tmp_path):
    reg = {"patterns": [_specified("foo")], "candidates": []}
    path = _write(tmp_path, reg, {"foo": _manifest("foo", cluster=[GOOD_INV])})
    assert _errors(check_patterns.validate(path)) == []


def test_malformed_realized_as_is_error(tmp_path):
    reg = {"patterns": [_specified("foo")], "candidates": []}
    bad = [{"id": "INV-XYZ-001", "statement": "x", "realized_as": {"app": "a"}}]  # no code/id
    path = _write(tmp_path, reg, {"foo": _manifest("foo", cluster=bad)})
    assert any("realized_as" in e.message for e in _errors(check_patterns.validate(path)))


def test_sibling_branch_cluster_is_validated(tmp_path):
    reg = {"patterns": [_specified("foo")], "candidates": []}
    manifest = _manifest("foo", cluster=[GOOD_INV])
    manifest["invariants"]["sibling_monotonic_branch"] = {"cluster": [{"id": "bad", "statement": "x"}]}
    path = _write(tmp_path, reg, {"foo": manifest})
    assert any("malformed invariant id" in e.message for e in _errors(check_patterns.validate(path)))


# --- cross-reference integrity ---------------------------------------------

def test_unknown_dependency_is_error(tmp_path):
    reg = {"patterns": [_specified("foo", depends_on="ghost")], "candidates": []}
    path = _write(tmp_path, reg, {"foo": _manifest("foo", cluster=[GOOD_INV])})
    assert any("depends_on unknown" in e.message for e in _errors(check_patterns.validate(path)))


def test_specified_depends_on_candidate_is_warning_not_error(tmp_path):
    reg = {
        "patterns": [_specified("foo", depends_on="floor")],
        "candidates": [{"id": "floor", "status": "candidate"}],
    }
    path = _write(tmp_path, reg, {"foo": _manifest("foo", cluster=[GOOD_INV])})
    findings = check_patterns.validate(path)
    assert _errors(findings) == []
    assert any(f.severity == check_patterns.WARN and "not-yet-specified floor" in f.message for f in findings)


def test_specified_missing_index_invariants_summary_is_error(tmp_path):
    reg = {"patterns": [_specified("foo", invariants="")], "candidates": []}  # index entry lacks the summary
    path = _write(tmp_path, reg, {"foo": _manifest("foo", cluster=[GOOD_INV])})
    assert any("index entry missing `invariants` summary" in e.message for e in _errors(check_patterns.validate(path)))


def test_specified_with_index_summary_passes(tmp_path):
    reg = {"patterns": [_specified("foo", invariants="INV-XYZ-001")], "candidates": []}
    path = _write(tmp_path, reg, {"foo": _manifest("foo", cluster=[GOOD_INV])})
    assert _errors(check_patterns.validate(path)) == []


def test_manifest_id_mismatch_is_error(tmp_path):
    reg = {"patterns": [_specified("foo")], "candidates": []}
    path = _write(tmp_path, reg, {"foo": _manifest("bar", cluster=[GOOD_INV])})
    assert any("!= registry id" in e.message for e in _errors(check_patterns.validate(path)))


def test_candidate_malformed_cluster_is_error(tmp_path):
    reg = {
        "patterns": [],
        "candidates": [{"id": "cand", "invariants": [{"id": "nope", "statement": "x"}]}],
    }
    path = _write(tmp_path, reg, {})
    assert any("malformed invariant id" in e.message for e in _errors(check_patterns.validate(path)))


# --- #234: success_metrics enforcement ---------------------------------------

def test_specified_missing_success_metrics_is_error(tmp_path):
    reg = {"patterns": [_specified("foo")], "candidates": []}
    manifest = _manifest("foo", cluster=[GOOD_INV])
    del manifest["success_metrics"]
    path = _write(tmp_path, reg, {"foo": manifest})
    assert any("success_metrics.metrics" in e.message for e in _errors(check_patterns.validate(path)))


def test_specified_empty_success_metrics_is_error(tmp_path):
    reg = {"patterns": [_specified("foo")], "candidates": []}
    path = _write(tmp_path, reg,
                  {"foo": _manifest("foo", cluster=[GOOD_INV], success_metrics={"metrics": []})})
    assert any("success_metrics.metrics" in e.message for e in _errors(check_patterns.validate(path)))


def test_specified_with_success_metrics_passes(tmp_path):
    reg = {"patterns": [_specified("foo")], "candidates": []}
    path = _write(tmp_path, reg, {"foo": _manifest("foo", cluster=[GOOD_INV])})
    assert _errors(check_patterns.validate(path)) == []


def test_candidate_missing_success_metrics_is_warn_not_error(tmp_path):
    reg = {"patterns": [], "candidates": [{"id": "cand", "status": "candidate"}]}
    path = _write(tmp_path, reg, {})
    findings = check_patterns.validate(path)
    assert _errors(findings) == []
    assert any(f.severity == check_patterns.WARN and "success_metrics" in f.message
               for f in findings)


def test_candidate_with_success_metrics_gets_no_warn(tmp_path):
    reg = {"patterns": [], "candidates": [
        {"id": "cand", "status": "candidate",
         "success_metrics": {"metrics": [{"id": "m1", "goal": "down", "desc": "d"}]}}]}
    path = _write(tmp_path, reg, {})
    assert not any("success_metrics" in f.message for f in check_patterns.validate(path))


# --- pattern-manifest ids must be copyable into an epic verbatim (#294) -----
#
# .claude/commands/architect.md:260 instructs /architect to fold an adopted
# pattern's invariant cluster into invariants.md "keeping the pattern's own
# stable ids verbatim". If a manifest id doesn't match the same three-segment
# KIND-SLUG-NNN grammar the traceability scanner uses (chief_wiggum.trace_ids
# .ID_RE), following that instruction produces an invariant the scanner can
# never see — the same silent-invisibility shape as #281. Every SHIPPED
# pattern's cluster ids (main cluster + any sibling branch) must be fully
# stable-ID parseable so this can't happen again.


def test_all_shipped_pattern_invariant_ids_are_stable_id_parseable():
    reg = json.loads((SCRIPTS.parent / "patterns" / "registry.json").read_text())
    unparseable = []
    for entry in reg.get("patterns", []):
        manifest_path = SCRIPTS.parent / entry["manifest"]
        manifest = json.loads(manifest_path.read_text())
        for e in check_patterns.cluster_entries(manifest.get("invariants")):
            cid = e.get("id", "")
            if not trace_ids.ID_RE.fullmatch(cid):
                unparseable.append(f"{manifest['id']}: {cid!r}")
    assert unparseable == [], "\n".join(unparseable)


def test_check_patterns_id_re_is_derived_from_trace_ids():
    # check_patterns.py's own ID_RE must not tolerate a shape trace_ids.ID_RE
    # rejects (e.g. the old INV-FOWR-M1 letter-suffix shape) — that gap is
    # exactly what let a pattern-manifest id go unparseable-yet-registry-valid.
    assert not check_patterns.ID_RE.match("INV-FOWR-M1")
    assert check_patterns.ID_RE.match("INV-FOWR-001")


# --- referral-invite-loop promotion (#139) ----------------------------------

def test_real_registry_passes_check_patterns():
    """The shipped registry (incl. the promoted referral-invite-loop) validates."""
    findings = check_patterns.validate()
    assert _errors(findings) == [], _errors(findings)


def test_referral_invite_loop_is_specified_with_grounded_cluster():
    reg = json.loads((SCRIPTS.parent / "patterns" / "registry.json").read_text())
    entry = next((e for e in reg["patterns"] if e["id"] == "referral-invite-loop"), None)
    assert entry is not None, "referral-invite-loop must be a specified pattern, not a candidate"
    assert entry["status"] == "specified"
    assert entry.get("depends_on") == "elevated-access-session"
    assert not any(c["id"] == "referral-invite-loop" for c in reg.get("candidates", []))
    manifest = json.loads(
        (SCRIPTS.parent / "patterns" / "referral-invite-loop" / "manifest.json").read_text())
    cluster = check_patterns.cluster_entries(manifest["invariants"])
    ids = [e["id"] for e in cluster]
    assert ids == [f"INV-RIL-00{n}" for n in range(1, 7)]
    # the token-discipline invariants cite the in-repo elevated-access-session grounding
    grounded = [e for e in cluster if isinstance(e.get("realized_as"), dict)
                and "elevated-access-session" in e["realized_as"].get("code", "")]
    assert {e["id"] for e in grounded} == {"INV-RIL-001", "INV-RIL-002", "INV-RIL-003"}


# --- #139 final promotions: the last four candidates --------------------------

FINAL_PROMOTIONS = {
    "reconciliation-sweep": ("INV-RSW", 7, "fetch-on-webhook-reconcile"),
    "feature-entitlements": ("INV-FE", 6, "entitlement-overlay"),
    "self-serve-billing-portal": (
        "INV-SBP", 6, "fetch-on-webhook-reconcile, feature-entitlements"),
    "transactional-email-and-dunning": (
        "INV-TED", 7, "provider-neutral-adapter, feature-entitlements"),
}


def test_final_four_are_specified_and_candidates_is_empty():
    reg = json.loads((SCRIPTS.parent / "patterns" / "registry.json").read_text())
    assert reg.get("candidates") == [], "#139 done looks like: zero remaining candidates"
    for pid, (prefix, n, dep) in FINAL_PROMOTIONS.items():
        entry = next((e for e in reg["patterns"] if e["id"] == pid), None)
        assert entry is not None, f"{pid} must be a specified pattern"
        assert entry["status"] == "specified"
        assert entry.get("depends_on") == dep
        # the index's invariants summary stays in sync with the manifest cluster
        assert entry["invariants"] == f"{prefix}-001..00{n}", entry["invariants"]


def test_final_four_clusters_are_complete_and_grounding_is_honest():
    """Every invariant carries exactly one honest grounding class: in-repo
    provenance, mined-anonymized provenance (mechanism-described, never a
    path), or an explicit design-derived marker. The anonymization policy is
    enforced with real checks: no file:line refs, no path separators, no
    source-file extensions in private provenance."""
    path_like = re.compile(r":\d+|\.(go|ts|tsx|js|py|rb|java)\b|/")
    for pid, (prefix, n, _) in FINAL_PROMOTIONS.items():
        manifest = json.loads(
            (SCRIPTS.parent / "patterns" / pid / "manifest.json").read_text())
        cluster = check_patterns.cluster_entries(manifest["invariants"])
        ids = [e["id"] for e in cluster]
        assert ids == [f"{prefix}-00{i}" for i in range(1, n + 1)], ids
        for e in cluster:
            grounding = e.get("grounding", "")
            in_repo = (isinstance(e.get("realized_as"), dict)
                       and "chief-wiggum" in e["realized_as"]["app"])
            mined = grounding.startswith("mined-anonymized")
            is_design = grounding == "design-derived"
            assert in_repo or mined or is_design, (
                f"{e['id']} has no honest grounding class")
            if mined:
                ra = e.get("realized_as")
                assert isinstance(ra, dict), f"{e['id']} mined without realized_as mechanism"
                code = ra.get("code", "")
                assert not path_like.search(code), (
                    f"{e['id']} leaks path-like provenance: {code}")


def test_dunning_half_is_flagged_aspirational():
    manifest = json.loads((SCRIPTS.parent / "patterns" /
                           "transactional-email-and-dunning" / "manifest.json").read_text())
    cluster = check_patterns.cluster_entries(manifest["invariants"])
    dunning = next(e for e in cluster if e["id"] == "INV-TED-006")
    assert dunning.get("grounding") == "design-derived"
    assert "ASPIRATIONAL" in dunning["statement"], (
        "issue #139 flags the dunning half aspirational — the invariant must say so")


# --- Privacy guard for all tracked files -------------------------------------

# To register a client, private repository, employer or work project, enter the
# name at a local prompt. Add the printed digest under the printed word count.
# For aliases or alternate spellings, enter each one separately.
#
# python3 -c 'import getpass, hashlib, re; w = re.findall(r"[^\W_]+", getpass.getpass()); print(len(w), hashlib.sha256(" ".join(w).casefold().encode()).hexdigest())'
#
# The committed list lets public CI check every checkout without a secret.
# Digests keep the names out of the source and diagnostics.
_PRIVATE_NAME_WORD = re.compile(r"[^\W_]+")
_PRIVATE_NAME_HASHES = {
    1: {
        "02499bfafea09cc5541d1cbe5114b2bd61ae080e7b41d2306b1dc2d7932c2e13",
        "b29212afdf2e906afaf2a5acbd2c7d25e28612829f275f39f5ad34fd71a61c9b",
        "cb63b82ce9f512e51b08add42ba58ca204901abc0df553fe5b90a51bff173d0d",
        "ebbb1a49eb8b2def323e8238ac3db271b768bd1184d5b932a8bc02ef040b0a2c",
    },
    2: {
        "07ad5f127338bc3c12012d84ef1ccbe5dd9012da72e4c6fcaec087154656da37",
        "3aacc2bf2040e3bb8521d37935aa7915a2f079ca96db92866fedc1427021a5fd",
        "9fbe277cb85243629c91e9dd51d550eeb2e7f6bcee68954c206253d87fe29324",
        "c4ff05a67f2cceb0de4d0a7364ba2e91a83b5b661ef1ec28ae205f1255f80fb8",
    },
}
_LOCAL_HOME_PATH = re.compile(
    r"(?:/(?:home|users|root)/|[a-z]:(?:/|\\+)users(?:/|\\+))[\w.-]+",
    re.IGNORECASE,
)
PATH_LIKE = re.compile(r":\d+|\.(go|ts|tsx|js|py|rb|java)\b")

# Allow only the quality artifacts (including the append-only journal) and
# Git's identity map, whose published addresses require an owner decision.
# Untracked files and other local checkouts are outside git ls-files.
_PRIVACY_EXCLUDED_TREE = "docs/quality/"
_PRIVACY_EXCLUDED_FILE = ".mailmap"


def _private_name_offsets(text):
    # Token windows catch names in case variants, hyphenated slugs and prose
    # wrapped across comment lines.
    matches = list(_PRIVATE_NAME_WORD.finditer(text))
    words = [match.group().casefold() for match in matches]
    for width, digests in _PRIVATE_NAME_HASHES.items():
        for start in range(len(words) - width + 1):
            candidate = " ".join(words[start:start + width]).encode()
            if hashlib.sha256(candidate).hexdigest() in digests:
                yield matches[start].start()


def _home_path_offsets(text):
    return (match.start() for match in _LOCAL_HOME_PATH.finditer(text))


def _tracked_privacy_findings(match_offsets, trees=()):
    root = SCRIPTS.parent
    tracked = subprocess.run(
        ["git", "ls-files", "--cached", "--deduplicate", "-z", "--", *trees],
        cwd=root, check=True, capture_output=True,
    ).stdout
    assert tracked, "Git returned no tracked files for the privacy scan"
    findings = []
    for filename in map(os.fsdecode, tracked.split(b"\0")[:-1]):
        if filename == _PRIVACY_EXCLUDED_FILE or filename.startswith(_PRIVACY_EXCLUDED_TREE):
            continue
        label = filename
        if next(match_offsets(filename), None) is not None:
            label = "<redacted tracked filename>"
            findings.append(label)
        path = root / filename
        if path.is_symlink():
            contents = os.readlink(path)
        else:
            contents = path.read_bytes().decode("utf-8", errors="surrogateescape")
        lines = {contents.count("\n", 0, offset) + 1 for offset in match_offsets(contents)}
        findings.extend(f"{label}:{line}" for line in sorted(lines))
    return findings


def _assert_no_private_names(trees=()):
    assert _PRIVATE_NAME_HASHES and all(_PRIVATE_NAME_HASHES.values()), (
        "The private-name digest list is missing or empty"
    )
    findings = _tracked_privacy_findings(_private_name_offsets, trees)
    assert not findings, "Private names in tracked files:\n" + "\n".join(findings)


# Keep the scoped checks and their case IDs for the quality ratchet.
def test_patterns_tree_names_no_private_repos():
    _assert_no_private_names(("patterns",))


def test_docs_and_workflow_commands_name_no_private_repos():
    _assert_no_private_names(("docs", ".claude/commands", "skills"))


def test_whole_public_tree_names_no_private_repos():
    _assert_no_private_names(("scripts", "tests", "templates", "patterns", "docs", ".claude", "skills"))


def test_tracked_files_have_no_private_names():
    _assert_no_private_names()


def test_tracked_files_have_no_local_home_paths():
    findings = _tracked_privacy_findings(_home_path_offsets)
    assert not findings, "Local home paths in tracked files:\n" + "\n".join(findings)


def test_all_manifest_private_provenance_is_path_free():
    """Every manifest cluster entry with non-chief-wiggum realized_as describes
    a mechanism — never a file:line or source-file path (policy applied to the
    pre-#139 mined manifests too, chief-wiggum#221)."""
    offenders = []
    for mf in sorted((SCRIPTS.parent / "patterns").glob("*/manifest.json")):
        manifest = json.loads(mf.read_text())
        for e in check_patterns.cluster_entries(manifest.get("invariants", {})):
            ra = e.get("realized_as")
            if not isinstance(ra, dict) or "chief-wiggum" in ra.get("app", ""):
                continue
            code = ra.get("code", "") + " " + ra.get("id", "")
            if PATH_LIKE.search(code) or "/" in ra.get("code", ""):
                offenders.append(f"{mf.parent.name}:{e.get('id')}: {ra}")
    assert offenders == [], "\n".join(str(o) for o in offenders)


# --- #229: platform-cost-observability ----------------------------------------

def test_platform_cost_observability_is_specified_with_honest_grounding():
    """The whole-bill spend surface: specified, mounted on the operator plane,
    one invariant reusing an in-repo cluster, a second borrowing a discipline
    without claiming realization, the rest honestly design-derived (no mined
    app surfaces its own platform spend yet)."""
    reg = json.loads((SCRIPTS.parent / "patterns" / "registry.json").read_text())
    entry = next((e for e in reg["patterns"] if e["id"] == "platform-cost-observability"), None)
    assert entry is not None, "platform-cost-observability must be a specified pattern"
    assert entry["status"] == "specified"
    assert entry.get("depends_on") == "multi-tenant-isolation"
    assert entry.get("feeds") == "improvement-loop"
    assert entry["invariants"] == "INV-PCO-001..007"

    manifest = json.loads(
        (SCRIPTS.parent / "patterns" / "platform-cost-observability" / "manifest.json").read_text())
    cluster = check_patterns.cluster_entries(manifest["invariants"])
    ids = [e["id"] for e in cluster]
    assert ids == [f"INV-PCO-00{n}" for n in range(1, 8)]
    # 001 cites the in-repo operator-plane cluster…
    grounded = {e["id"]: e["realized_as"]["code"] for e in cluster
                if isinstance(e.get("realized_as"), dict)
                and "chief-wiggum" in e["realized_as"]["app"]}
    assert set(grounded) == {"INV-PCO-001"}
    assert "multi-tenant-isolation" in grounded["INV-PCO-001"]
    # …and every other invariant is explicitly design-derived, never unmarked.
    for e in cluster:
        if e["id"] not in grounded:
            assert e.get("grounding") == "design-derived", e["id"]
    # 002 borrows the deployment-release discipline WITHOUT claiming realization
    # (INV-DRL-004 proves a deploy identity that cannot read secrets — a
    # different identity than the spend reader; codex review round 1).
    identity = next(e for e in cluster if e["id"] == "INV-PCO-002")
    assert "realized_as" not in identity
    assert "not realized by it" in identity["statement"]
    # the settling window is re-read + idempotently replaced, never frozen at
    # first write (codex review round 1 blocker)
    settling = next(e for e in cluster if e["id"] == "INV-PCO-004")
    assert "idempotently replaces" in settling["statement"]
    # …and finality is provisional: post-window corrections reopen the day
    # (codex round 2 — late-metered usage / invoice-time adjustments)
    assert "never immutability" in settling["statement"]
    # dead-man's-switch knob is per-source (codex round 2 MEDIUM)
    assert manifest["parameters"]["staleness_alert_after"]["type"] == "object"
    # completeness round: sources are disjoint (no cross-source double count),
    # a stalled ingest alerts out-of-band (dead-man's switch), and alert rungs
    # are send-once + re-armed — the three recurring failures the opus
    # completeness lens found unforbidden.
    attribution = next(e for e in cluster if e["id"] == "INV-PCO-005")
    assert "exactly once" in attribution["statement"]
    assert "superseded" in attribution["statement"]
    alerts = next(e for e in cluster if e["id"] == "INV-PCO-007")
    assert "absence of fresh data" in alerts["statement"].lower()
    assert "re-arms" in alerts["statement"]
    # the fidelity metric replaced the degenerate registration-share metric
    metric_ids = [m["id"] for m in manifest["success_metrics"]["metrics"]]
    assert "api_sourced_spend_share" in metric_ids
    assert "ledger_vs_invoice_variance" in metric_ids
    assert "spend_source_coverage" not in metric_ids
    # the whole-bill invariant names the off-cloud meters (LLM et al.)
    whole_bill = next(e for e in cluster if e["id"] == "INV-PCO-006")
    assert "LLM" in whole_bill["statement"]


def test_platform_cost_observability_gcp_binding_registered():
    """The stack binding exists, is honestly flagged aspirational, and the
    known-gaps ledger admits the surface is unbuilt."""
    stack_dir = SCRIPTS.parent / "patterns" / "stacks" / "gcp-serverless-saas"
    stack = json.loads((stack_dir / "manifest.json").read_text())
    binding = stack["bindings"].get("platform-cost-observability")
    assert binding is not None, "stack must register the platform-cost-observability binding"
    assert (stack_dir / binding["recipe"]).exists()
    assert "aspirational" in binding["source"]
    assert any("platform spend" in gap for gap in stack["known_gaps"])


# --- grounded-sales-chat: harvested public pre-signup assistant ---------------

def test_grounded_sales_chat_is_specified_with_honest_grounding():
    """The harvested landing-page sales assistant: specified, monetization,
    a nine-invariant mined-anonymized cluster (mechanism-described, path-free
    per the #221 policy), with exactly one honestly-flagged design-derived
    clause — the transcript-retention requirement promoted from the mined
    gap."""
    reg = json.loads((SCRIPTS.parent / "patterns" / "registry.json").read_text())
    entry = next((e for e in reg["patterns"] if e["id"] == "grounded-sales-chat"), None)
    assert entry is not None, "grounded-sales-chat must be a specified pattern"
    assert entry["status"] == "specified"
    assert entry["category"] == "monetization"
    assert entry.get("depends_on") == "provider-neutral-adapter"
    assert entry.get("feeds") == (
        "frictionless-onboarding, platform-cost-observability, improvement-loop")
    assert entry["invariants"] == "INV-GSC-001..009"
    assert not any(c.get("id") == "grounded-sales-chat"
                   for c in reg.get("candidates", []))

    manifest = json.loads(
        (SCRIPTS.parent / "patterns" / "grounded-sales-chat" / "manifest.json").read_text())
    cluster = check_patterns.cluster_entries(manifest["invariants"])
    assert [e["id"] for e in cluster] == [f"INV-GSC-00{i}" for i in range(1, 10)]
    assert manifest["success_metrics"]["metrics"], (
        "specified patterns must declare non-empty success_metrics.metrics")
    for e in cluster:
        grounding = e.get("grounding", "")
        assert grounding.startswith("mined-anonymized"), (
            f"{e['id']} must carry mined-anonymized grounding")
        assert isinstance(e.get("realized_as"), dict), (
            f"{e['id']} mined without a realized_as mechanism description")
    # the one design-derived strengthening is named, and only there
    retention = next(e for e in cluster if e["id"] == "INV-GSC-007")
    assert "design-derived" in retention["grounding"]
    assert "retention" in retention["statement"]
    assert not any("design-derived" in e.get("grounding", "")
                   for e in cluster if e["id"] != "INV-GSC-007")
    # the headline technique travels with the pattern
    closure = next(e for e in cluster if e["id"] == "INV-GSC-002")
    assert "COMPLETE" in closure["statement"]
