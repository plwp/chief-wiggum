# Gate rollout: report-only before blocking

A **gate** is a script that can hard-fail a workflow (`/architect`, `/implement`,
`/implement-wave`, `/close-epic`) — traceability, single-writer, unresolved-markers,
ratchet, the SaaS NFR gate. A gate that is *noisy on real code is worse than no gate*:
it hard-fails a workflow on false positives, and the operator learns to `--force` past
it — which erodes trust in **every** gate.

This is not hypothetical. `check_single_writer.py` (the single-writer gate) shipped wired
as a blocker and false-positived heavily on the first real polyglot repo (comments, Go
`:=`, in-memory assignments, TS interface fields — see the precision fix in the git
history for `#93`). The lesson generalizes.

The mirror-image failure — a gate that is *silent when it is most broken* — is
governed by [fail-closed.md](fail-closed.md): the four-state
`pass | findings | inapplicable | error` outcome, the measured denominator every
gate prints, and the per-gate audit of which checkers still render "failed to
run" as "passed" (chief-wiggum#289).

## The rule

**Every new hard-fail gate ships report-only first, and is validated on a real,
already-shipped repo before it is wired as a blocker.**

Concretely:

1. **Report-only is the default; blocking is an explicit opt-in.** The gate scripts
   already enforce this shape: they print their findings and **exit 0** unless you pass
   `--gate` (`check_single_writer.py`, `check_traceability.py`, `ratchet.py`) or the
   equivalent blocking flag (`saas_gate.py --gate`). Running a gate **without** its
   `--gate` flag is report-only mode — use it during bring-up.

2. **Prove precision on real code before promoting to blocking.** Run the new gate
   report-only against at least one real, already-shipped target repo and inspect the
   finding set. An acceptable false-positive rate is the bar for promotion — attach the
   dry-run findings to the change that wires the gate into a workflow with `--gate`.

3. **Log what a gate does NOT cover.** If a gate has known blind spots or residual false
   positives (e.g. the single-writer gate cannot, by regex alone, tell an audit-log
   `bson.M{"field": …}` from a provider `$set`), document them next to the gate and in
   its `--help`, and prefer precise metadata (`sanctioned_writers`, `--exclude`) over
   silently accepting noise.

## Why report-only is already the mechanism

None of the gate scripts fail on their own — a workflow *chooses* to make a gate
blocking by passing `--gate`. So "report-only" needs no new flag: it is what a gate does
when a workflow (or a human, during validation) runs it without `--gate`. When adding a
gate to a workflow, land the report-only invocation first (surface findings in the run
output), and only switch it to `--gate` once step 2 is satisfied.

## Checklist for adding a gate

- [ ] Gate exits 0 in its default (no-`--gate`) mode and prints findings.
- [ ] Dry-run against a real shipped repo; false-positive rate is acceptable.
- [ ] Known limitations documented in the script docstring/`--help` and its `docs/` page.
- [ ] Wired into the workflow report-only first; promoted to `--gate` in a follow-up that
      cites the dry-run.

## Gate ledger

| Gate | Script | Blocking flag | Status |
| --- | --- | --- | --- |
| Traceability | `check_traceability.py` | `--gate` | blocking (`/architect`, `/close-epic`); **gate-validation record: passed** (#168, retroactive); widened to a three-state `applicable\|inapplicable\|error` outcome by chief-wiggum#281/#289 — two new blocking soundness finding classes, `malformed_ids` (declaration-position near-miss stable IDs, e.g. the two-segment `INV-001` shape) and `unparsed_artifacts` (an ID-bearing artifact present with content but zero parseable IDs); `error` fails BOTH `--gate soundness` and `--gate coverage` and is never `--write-links`-eligible. Precision proven report-only across this repo's own real `docs/epics/*/`, `templates/formal-models/examples/`, and `patterns/*/` corpus (zero false positives) before folding into `soundness_ok` — see the dry-run evidence cited in the #281 PR |
| Single-writer | `check_single_writer.py` | `--gate` | blocking (precision fix in #93); **gate-validation record: passed** (#168, retroactive) |
| Unresolved markers | `check_unresolved.py` | (blocks by default) | blocking (`/implement-wave`); **no `--gate` flag exists** — the ledger claimed one until chief-wiggum#289 corrected it. A workflow runs this to decide whether dependent work may proceed, so a marker blocks wherever it is run. Widened to the four-state outcome by #289: an artifact present that the scanner could NOT read is `error` (exit 1), never the "OK: no unresolved markers found" it printed before |
| Ratchet: pass-set + contract hashes | `ratchet.py check` | (blocks by default) | blocking (`/implement`, waves, `/close-epic`); **gate-validation record: passed** (#184, retroactive); a pass-set case may be quarantined out of the high-water via the journaled `record --retire-case` waiver (#278) — the quarantine LISTING is report-only, and an expired quarantine blocks through the existing `missing_tests` class, so no new blocking finding class was introduced and the record's eight trials still cover it |
| **Ratchet: complexity + relative churn** | `ratchet.py check --gate-quality` | `--gate-quality` | **NEW — report-only** (#110); validate on a shipped repo before wiring as a blocker |
| SaaS NFR | `saas_gate.py --gate` | `--gate` | blocking (`/saas-gate`); **gate-validation record: passed** (#184, fixture-served local-server target per CTR-fh-044) |
| **Minimal-CI** | `ci_scaffold.py` | `--gate` | **report-only** (#111); wired into `/close-epic` report-only; **gate-validation record: passed** (#184) — `--gate` may now be wired per INV-fh-003 |
| **AI-slop signals (code survival + duplication)** | `quality_slop_gate.py` | `--gate` | **report-only** (#113); `/close-epic`; **gate-validation record: passed** (#184, fixture band-file target per CTR-fh-044 — validates the banding/verdict logic, not the external engines) |
| Architecture model consistency | `check_architecture.py` | `--gate` | report-only in `/architect` (#174); **gate-validation record: passed** (#184, one seed per frozen `CHECKS` entry per ADR-fh-06) |
| **Traceability: suspect-link propagation** | `check_traceability.py` (`suspect_links`) | none yet | **NEW — report-only** (#169); does not affect `coverage_ok`/the `--gate coverage` exit code; `ratchet.py check`/`regressed` surface the same sidecar cross-reference visibly. Promote once a dry-run across a real epic's link churn shows an acceptable false-positive rate (see docs/traceability.md) |
| **EU AI Act (Art. 5 prohibited practices, Art. 6(4) derogation documentation, Art. 50 transparency — in-force layer only)** | `check_ai_act.py` | `--gate` | **NEW — report-only** (#316); wired report-only into `/architect` (Step 4j, classification soundness) and `/close-epic` (Step 2j2, Art. 50/5/6(4) coverage); no workflow passes `--gate` until a dry-run against a real shipped target and a `docs/quality/validation/check_ai_act.json` record exist. Absence of `docs/compliance/ai-act.json` is itself a `findings` outcome (never a silent pass) — Art. 6(4) makes the classification's non-existence distinguishable from a recorded "not high risk". The Chapter III high-risk conformity pack is deliberately out of scope (Digital Omnibus deferral; harmonised standards don't exist yet) |
| **External-interface provenance** | `check_interface_provenance.py` | `--gate` | **NEW — report-only** (#350); wired report-only into `/architect` (Step 6). An operation declared `"external": true` must cite `observed_fact` or `api_doc` provenance, or carry an unresolved marker. No workflow passes `--gate` until a `docs/quality/validation/check_interface_provenance.json` record exists. `external` is deliberately NOT schema-required — the omission evasion (guess a vendor route, never declare it) is not mechanically closable, so the gate reports a named **declaration gap** whenever operations exist and none are external — outcome `inapplicable`, never `pass`, since zero of zero verified is not evidence (the first cut of this gate returned `pass` there, and the 22-epic dry-run caught it). #350 also proposed a hedge-prose lint ("best-effort", "approximation", "assumed"); it was measured against 314 shipped epic artifacts in 9 repos and REJECTED — `best-effort` alone fired 84 times, every hit a genuine design property ("a best-effort emitter"). Presence of a cited source is decidable; intent in prose is not |
| **External-integration smoke** | `check_external_smoke.py` | `--gate` | **NEW — report-only** (#353); wired report-only into `/close-epic` (Step 2j3). Every system declared `"external": true` with an `external_system` name (#350) needs one real round-trip, marked `@cw-smoke <system> [case=...]` — the third tag in the `@cw-*` family after `@cw-writes`/`@cw-emits`. Deliberately does NOT reuse `ratchet.parse_junit_xml`, which returns passing case ids only and collapses `skipped` in with `failure`/`error`: that collapse is the very conflation this gate exists to stop, so it parses the three states itself. A SKIPPED smoke is `unverified` and blocking-eligible, never a pass. An unpinned annotation cannot reach `verified` (file-fallback matching would let an unrelated passing test in the same file award the pass) but can still reach `unverified`/`failed` — weak evidence may raise an alarm, never grant one. No workflow passes `--gate` until a `docs/quality/validation/check_external_smoke.json` record exists |
| **Boot-and-hit** | `check_boot_and_hit.py` | `--gate` | **NEW — report-only** (#352); wired report-only into `/close-epic` (Step 2j4) and `/implement-wave`'s wave integration check (item 4, replacing a "if services can be started… verify health endpoints respond" line whose two conditionals are what let the wiring bug through). Probes every non-`external` operation in `contracts.json` against a RUNNING instance; reaching the base URL is itself the startup-panic check. Two deliberate abstentions, neither a finding: mutating methods are not probed without `--probe-mutating` (firing DELETE at a live service destroys data — a gate that damages what it inspects is worse than no gate), and parameterized paths are `unprobeable` without `--path-param` (a 404 from an invented id means "no such record" as readily as "not registered", the exact question being asked). No `--base-url` is `inapplicable`, never `pass`. The entrypoint rule is the CONJUNCTION #352 asked for — no tests AND no boot coverage. No workflow passes `--gate` until a `docs/quality/validation/check_boot_and_hit.json` record exists |
| **Behavioural eval** | `check_behavioral_eval.py` | `--gate` | **NEW — report-only** (#354); wired report-only into `/close-epic` (Step 2j5), for products shipping an agent with tools. Reads the target's `docs/quality/behavioral-evals.json` golden set plus its RESULTS and asserts the outcome — the expected tool was actually called — not that config was well-formed. A pass with no recorded `called_tools` is `unverified`, never `verified`: exit status is not behaviour. A declared tool with no case is `no_case`. Deliberately ships NO lint for the sibling finding (a semantically circular schema — `get_date_info` requiring an `isoDate` to tell you today's date): the plausible heuristic is the same unmeasured prose-intent guess that was rejected for #350's hedge lint, and there is no corpus of real tool schemas to measure its precision against. No workflow passes `--gate` until a `docs/quality/validation/check_behavioral_eval.json` record exists |
| **Fixture provenance** | `check_fixture_provenance.py` | `--gate` | **NEW — report-only** (#351); wired report-only into `/close-epic` (Step 2j6). A test double for a declared external system must be derived from a real captured interaction — `@cw-fixture <system> capture=<path>`, the fourth tag in the `@cw-*` family — and the capture must carry `captured_at`/`source`, so an invented file cannot satisfy the check as well as a real one (the obvious evasion). `no_fixture` is REPORTED and never a finding: not every external system needs a double, and inventing that requirement would be noise. Companion recorder `scripts/record_capture.py` stamps the provenance and records request header values as `<not recorded>` — every one of them, not just the obviously-secret names, since guessing which custom header carries a credential is the guess that leaks one. Cannot tell whether a capture is FAITHFUL (it may be edited afterwards) — that is `check_external_smoke.py`'s question. No workflow passes `--gate` until a `docs/quality/validation/check_fixture_provenance.json` record exists |
| **Performance** | `check_perf.py` (via `saas_gate.py`) | `--gate` | **NEW — report-only** (#524); runs inside `/saas-gate`'s `performance` category. Three static rules with file:line output (`write-on-read` from a GET handler, `unbounded-list`, `read-in-loop`), a cold and warm walk against each operation's and screen's `latency_budget_ms` (default 2000 ms for GET operations and staff screens), and a production p50/p95 line for the morning briefing. Never walks build output; never fires a mutating request without `--probe-mutating`. Dry-run on a real shipped repo: 17 findings on main (7 in the areas of 4 open perf tickets, 2 false positives), and the reverted #434 fix adds 18 more, all on the reverted path. PR #527's review found five fail-open bugs; each is now a planted trial. Record: `docs/quality/validation/perf-gate.json` (report-only; not yet the full seeded protocol). See [perf-gate.md](perf-gate.md) |
| **Handler-family protections** | `check_handler_family.py` | none | **NEW — report-only** (#378); sibling counts accompany every finding, including thin families. Precision is measured in use before any promotion; planted tests prove detection, not real-world precision. See below. |

## Handler-family check (#378): measure precision in use

The check ships report-only on thin evidence. No available handler-family corpus
supports a credible precision estimate yet. **Measure precision in use before
any promotion**; there is no `--gate` flag and no blocking workflow invocation.
The manual sibling review remains necessary.

```bash
"${CW_PY:-python3}" "$CW_HOME/scripts/check_handler_family.py" --source "$TARGET_REPO"
# Explicitly compare related handlers spread across sibling packages:
"${CW_PY:-python3}" "$CW_HOME/scripts/check_handler_family.py" --source "$TARGET_REPO" \
  --family 'internal/endpoints/*' --json
```

Go `net/http` handlers are grouped by source-relative package directory and
receiver type by default (free functions form their own group). Each repeated
`--family` directory glob defines one explicit group, across receiver types;
only matching directories participate in that mode. Overlapping groups report
`error`. Choose groups by the product's route responsibilities, not to get a
desired result. No metadata location is assumed or written.

A protection is reported only when **every other handler** in its family has
its lexical signal: named semaphore channel operations or acquire calls,
`clientip.Derive` / client-IP helper calls, and blacklist calls. Each finding
includes `file:line`, handler, family, protection, sibling count (excluding the
flagged handler), and the siblings' locations. Even one sibling can raise a
report; the visible denominator prevents presenting it as a strong norm.
JSON and text carry `pass | findings | inapplicable | error`, with counts of
files, handlers and compared families. No comparable family is `inapplicable`;
missing source or unreadable source files are `error`, even on a partial scan.
All report outcomes exit 0; invalid CLI arguments exit 2.

The scanner reuses the performance check's Go lexer and function discovery.
Comments, string literals, tests, generated files and dependency/build output
do not vote. It checks direct function bodies, not helpers, middleware, import
aliases or other frameworks/languages. It cannot prove non-blocking acquisition,
fail-closed derivation, execution order or that a guard covers every path.
It compares all handlers without guessing which ones touch external resources;
health/public routes may legitimately differ. A `pass` means no signal omission
in the measured families, not verified security.

During use, retain the report with the revision and chosen family globs in the
target's review evidence. Label each finding confirmed omission, false positive
(with reason, including protection supplied elsewhere or a legitimate exception),
or unreviewed. Report confirmed / (confirmed + false positive) alongside raw
counts, unreviewed count and family sizes; no reviewed findings means precision
is **unmeasured**, never 100%. Before proposing promotion, attach reviewed runs
from shipped code with enough sibling evidence, known blind spots, and the
passing validation record required by `docs/gate-validation.md`. Synthetic
planted omission-and-repair tests alone do not meet that bar.

## From convention to protocol: `docs/gate-validation.md` (#168)

The rule above ("validated on a real, already-shipped repo") was, until #168,
a human judgment call checked by convention — a dry-run's findings attached to
a PR, reviewed by eye. `docs/gate-validation.md` makes it a **mechanical
protocol**: a per-gate `validation/<gate>.json` record (seeded-defect trials —
including mandatory evasion classes — plus clean-corpus runs with coverage
evidence and an authority-boundary statement), enforced by
`scripts/check_gate_validation.py`. `/close-epic` refuses to pass `--gate` to
a checker lacking a passing record. Traceability and single-writer (both
predating the doctrine) carry retroactively-completed records as of #168; #184
extended the protocol to the five remaining blocking-capable gates — ratchet,
SaaS-NFR, minimal-CI, AI-slop-signals, and architecture-model consistency —
each with a hash-derived `--scanner-version`, live-verified seeded trials
(re-executed by `tests/test_gate_validation_retroactive.py` and the per-gate
suites), and a journaled record under `docs/quality/validation/`. The
non-deterministic targets (SaaS-NFR's live URL, AI-slop's tool bands) are
pinned to fixture harnesses — a scripted local HTTP server and recorded band
files — per CTR-fh-044, so their clean-corpus runs are reproducible in CI.

### Declaration-gate validation (#437)

Interface provenance, fixture provenance, boot-and-hit, and behavioural eval
remain **report-only**. Their executed omission seeds certify the optional
declaration boundary; none proves inventory completeness. Each now carries a
failed validation record because an unsupported artifact shape hides a broken
instrument, and synthetic clean coverage does not establish shipped-product
precision. See [the per-gate results](gate-validation.md#declaration-gate-dispositions).
Record presence alone never permits promotion: `passing == true` is required.
