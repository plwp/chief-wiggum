# Gate validation: proving a gate deserves to block

`docs/gate-rollout.md` established the rule that a new gate ships report-only
and is "validated on a real, already-shipped repo before it is wired as a
blocker." That rule was prose — a human judgment call about "an acceptable
false-positive rate." This doc makes it a **protocol**: a per-gate record with
a fixed schema, produced by actually running seeded defects and clean corpora,
that `/close-epic` checks mechanically before it will let a gate block.

This is deliberately a **manual/scripted protocol**, not an automated
"designer" that invents seeds for you. Building that generator is deferred
until the gate count makes hand-authoring seeds a real burden (cost-lens
trigger: revisit past 5 gates). Below 5 gates, a human writing 3-6 seeds per
gate is cheaper than a meta-tool to write them. *(That trigger has since
fired — 7 records — and chief-wiggum#218 shipped the designer, report-only;
see "The designer" below. The records themselves stay hand-authored; the
designer audits them.)*

## Why this exists

Two things a gate ledger entry and a `--help` string cannot show:

1. **Does the gate actually fire on the defect it claims to catch?** A gate
   that has never been run against an injected instance of its own claim is
   an assertion, not a proof.
2. **Does the gate's "clean" verdict mean anything?** A gate that finds
   nothing because it never looked (a broken glob, an empty file list, a
   silently-skipped scan) is indistinguishable from a gate that looked
   everywhere and found nothing — unless the record also shows *what* it
   exercised.

Live telemetry (`factory_log.py`'s `gate`/`escape` events, `/reflect`'s
recall numbers) tells you how a gate performs **after** it ships. This
protocol is the **pre-flight** check: proving the gate deserves live traffic
in blocking mode at all.

## The record: `docs/quality/validation/<gate>.json`

One JSON record per gate, at `docs/quality/validation/<gate>.json` — sibling to
the ratchet's own state (`docs/quality/ratchet-journal.jsonl` corroborates the
record; see "Recording results"). The record lives **in the repo that ships the
gate**: CW's own gate suite (`check_single_writer`, `check_traceability`, ...)
carries its records in the chief-wiggum repo; a target repo hosting gates of
its own keeps theirs at the same relative path. Schema:
`templates/gate-validation-record-schema.json`.

```json
{
  "gate": "check_single_writer",
  "protocol_version": "1",
  "scanner_version": "<hash from --scanner-version>",
  "telemetry_dependent": false,
  "concurrency_applicable": false,
  "concurrency_note": "static analysis over checked-in source scans deterministically; no runtime concurrency channel to evade",
  "authority_boundary": {
    "proves": "every writer of a controlled field outside sanctioned_writers is reported as a violation, over the file extensions/paths the scanner walks",
    "artifact": "a git worktree copy of the target repo's tracked source tree",
    "assumptions": [
      "the field's controlling invariant carries well-formed controls_field + sanctioned_writers metadata",
      "vendor/node_modules/dist/build subtrees are out of scope by design (SKIP_PARTS)",
      "a writer that never appears as a literal quoted/assigned token (fully dynamic field construction) is not detectable by a regex scanner"
    ]
  },
  "seeded_defect_trials": [
    {
      "seed_id": "sw-direct-01",
      "seed_class": "direct",
      "seed_version": "1",
      "repo": "tests/fixtures/gate_validation/single_writer_clean",
      "sha": "sha256:<content digest of the corpus — check_gate_validation.corpus_digest>",
      "injected": "re-add ChangePlan: an unsanctioned second writer of provider.stripe_plan",
      "expected": "fire",
      "result": "fired",
      "passed": true
    }
  ],
  "clean_corpus_runs": [
    {
      "repo": "tests/fixtures/gate_validation/single_writer_clean",
      "sha": "sha256:<content digest of the corpus — check_gate_validation.corpus_digest>",
      "findings": 0,
      "coverage": {"writers_found": 4, "invariants_checked": 4},
      "passed": true
    }
  ],
  "status": "passed",
  "validated_at": "2026-07-19T00:00:00Z",
  "validated_by": "chief-wiggum#168",
  "ratchet_record_id": "rec-00001"
}
```

### Seeded-defect trials

Each seed is one row: inject the defect into a worktree copy of a real,
already-shipped repo, run the gate, and record whether it fired. A seed's
`seed_class` groups it into one of four buckets:

- **`direct`** — the textbook instance of the claim the gate makes (at least
  one direct trial is required). This is the sanity check: if the gate can't
  catch the obvious case, nothing else matters.
- **`evasion-*`** — seed classes derived mechanically from the gate's claim
  inventory that probe how the gate could be dodged, not just triggered.
  Every gate's seed set MUST include an attempt at each of:
  - `evasion-omission` — the defect exists but is not phrased/placed the way
    the gate's "obvious" detector expects (e.g. hidden inside a nested/
    anonymous scope with no direct enclosing symbol).
  - `evasion-config-indirection` — the defect is reached through a layer of
    indirection (a shared helper/wrapper, a config-driven dispatch) instead
    of the literal shape the gate greps for.
  - `evasion-sampling-gap` — the defect lives in a part of the artifact the
    gate's own scope rules exclude or under-sample (an excluded directory, an
    unscanned file extension, a rarely-exercised code path).
  - `evasion-concurrency` — **where applicable**: the defect only manifests
    under concurrent/racing writers. A gate whose artifact has no concurrent
    dimension (e.g. a single-pass static scan of checked-in source) marks
    `concurrency_applicable: false` with a `concurrency_note` justifying why,
    instead of omitting the seed silently.
- **`instrumentation-deleted`** — **mandatory for any telemetry-dependent
  gate** (`telemetry_dependent: true`): the seed removes/disables the
  instrumentation the gate reads (a log line, a metric, an emitted event) and
  proves the gate visibly reports "no signal" rather than a false "clean."
  Gates with no telemetry dependency (static source/doc scanners) set
  `telemetry_dependent: false` and omit this seed.
- **`instrument-broken`** — the **runtime analogue** of
  `instrumentation-deleted`, for gates that parse an artifact rather than read
  telemetry. The subject under test is left completely intact; only the gate's
  ability to *see* it is destroyed (an artifact re-authored in a shape the
  gate's grammar cannot parse, a scanner that covers 0 of N inputs, a helper
  subprocess that dies). It proves the gate reports a loud failure rather than
  the same green it prints when there is genuinely nothing wrong.

  This is the seed class for the "failed to run = pass" defect family
  (chief-wiggum#289), and it is **mandatory for every gate, unconditionally**.

  There is no opt-out, deliberately. Every shipped gate parses an artifact or
  probes a target, so every one of them has an instrument that can break while
  its subject stays perfectly intact — the #289 audit found that in **13 of 14
  gates a broken instrument was byte-identical to a clean pass**. A conditional
  mandate would recreate the hole, because the gate most likely to omit the
  declaration is precisely the one that never considered the failure mode.
  Unlike `instrumentation-deleted`, which is genuinely telemetry-specific,
  there is no gate for which "what happens when I cannot see my subject?" is an
  inapplicable question.

  All seven shipped records carry a genuinely-passing trial, so the promotion
  retro-failed nothing.

  When writing one, certify the **state**, not merely fired/not-fired: a
  broken-instrument seed often trips an *existing* finding class as a side
  effect (in #281's case, dangling annotations), so a fired/not-fired assertion
  alone can pass even if the new detection was never implemented.

**A seed's `expected` outcome is not always `fire`.** A seed that targets a
scanner's *documented* scope boundary (e.g. vendor/ exclusion, an unscanned
file extension) legitimately expects `"no-fire"` — the point of that trial is
to prove the boundary is exactly what the authority-boundary statement
claims, not to pretend the gate is omniscient. `passed` is `result ==
expected`, not `result == "fired"`. A trial whose IN-SCOPE claim silently
fails to fire (`expected: "fire"`, `result: "not-fired"`) is a genuine defect
in the gate and must set the record's overall `status` to `"failed"`.

### Optional declarations and the omission case (chief-wiggum#437)

**A declaration-driven gate may report omission as inapplicable (n/a), but
may not waive the omission trial.** The mandatory `evasion-omission` seed
must actually delete the optional applicability declaration while leaving the
underlying defective subject in place. Record `expected: "no-fire"` and
`result: "not-fired"` when that is the documented boundary, and certify the
observed `outcome: "inapplicable"` explicitly in the trial's `injected`
account and replay assertions. There is no `expected: "n/a"` or exemption
from the seed class. An inapplicable run is never a clean-corpus run: clean
evidence must exercise an applicable subject with nonzero coverage.

The authority boundary must name the exact prerequisite (for example,
`external: true`, an annotated double, a served-route declaration plus a
running base URL, or an eval spec), state what disappears from coverage when
it is omitted, and say **declaration completeness is not proven**. A checker
of declared interfaces cannot claim to discover undeclared interfaces or
prove that a product needs no declarations. If another check or human review
is responsible for inventory completeness, name that dependency; do not
claim it was exercised without evidence.

Also run an omission **within** the declared scope when applicable: retain
the declaration and omit its required evidence, case, capture, or route
registration. If that is part of the gate's claim, it must fire. A legitimate
applicability boundary cannot excuse a missed in-scope defect. Partial
inventory omission may leave other declared items passing; record that
narrower boundary too. For fixture provenance, removing the entire annotation
currently reports `no_fixture` without a finding: this proves only the
annotated-double boundary, never completeness of the double inventory.

Removing a declaration is distinct from breaking the instrument. An artifact
that is present but reauthored in an unreadable grammar is an
`instrument-broken` seed and must report `error`; calling that inapplicable
or a zero-item pass fails validation. All other mandatory seeds, provenance,
applicable clean coverage, and the real shipped-repo precision requirement
still apply before promotion.

### Declaration-gate dispositions

The four records authored for #437 use the public synthetic corpus
`tests/fixtures/gate_validation/declaration_gates_clean`. Every clean and
seeded row is executed by `tests/test_declaration_gate_validation.py`, through
the real gate CLIs. Boot-and-hit uses a local HTTP server, including an
actual overlapping request; behavioural eval uses recorded synthetic JSON
and junit results, without calling a live model. Scanner fingerprints and
corpus digests bind the records to those executions; the ratchet journal
corroborates each record. Failed validation events carry no suite scorecard
and grant no blocking authority.

| Gate | Declaration omission observed | Disposition and reason |
| --- | --- | --- |
| `check_interface_provenance` | Deleting `external: true` leaves an unsourced operation but reports `inapplicable`. | **Report-only, validation failed:** a contracts artifact with `entities` reauthored as an object also becomes `inapplicable`, masking a broken instrument. |
| `check_fixture_provenance` | Deleting `external: true` leaves a hand-authored double but reports `inapplicable`; deleting only its annotation yields `no_fixture`. | **Report-only, validation failed:** the same unreadable contracts shape becomes `inapplicable`, leaving the doubles unchecked. |
| `check_boot_and_hit` | Deleting all served-route declarations yields `inapplicable`; deleting only an unwired `/page` leaves `/health` passing. | **Report-only, validation failed:** an unreadable contracts shape becomes `inapplicable` despite the healthy running server. |
| `check_behavioral_eval` | Deleting the optional spec leaves bad recorded tool results but reports `inapplicable`. | **Report-only, validation failed:** a spec reauthored as a JSON array becomes a zero-case `pass`. |

These failures are separate from the settled omission boundary. Each record
also includes a passing invalid-JSON broken-instrument trial: malformed bytes
are detected, but unsupported artifact shapes are not. The records retain
the failed trials (`expected: "fire"`, `result: "not-fired"`, `passed: false`,
`status: "failed"`); no workflow gains `--gate`. Repairing those failures and
running an applicable, real shipped-product precision trial are prerequisites
for promotion. Synthetic clean runs establish reproducibility and verdict
behaviour, not that further precision evidence. External smoke has a separate
validation effort and is outside these four dispositions.

Adding boot-and-hit fingerprint support also changes the existing SaaS gate's
transitive scanner fingerprint. Its five existing seeds and clean HTTP corpus
were re-executed and its record refreshed; that revalidation does not change
the four report-only dispositions above.

Replay the evidence with:

```bash
python3 -m pytest -q tests/test_declaration_gate_validation.py
python3 scripts/check_gate_validation.py \
  check_interface_provenance check_fixture_provenance \
  check_boot_and_hit check_behavioral_eval --format json --gate
```

The replay tests pass when the records match actual results; the second
command exits **1**, correctly refusing promotion for all four failed records.

Seeds are **versioned separately from the gate's own code**
(`seed_version`, independent of `scanner_version`) so a gate implementation
can't quietly "pass" by having its seed suite edited in lockstep with a
weakened implementation — the same overfitting concern the ratchet's hashed
contract blocks addresses for contracts. Bumping `scanner_version` alone does
not revalidate a gate; the seeded trials must be re-run and the record
re-authored.

### Clean-corpus runs

At least one run against a known-good state (`repo` + `sha`) with **zero
findings** is required — but "no findings" alone is not evidence, it's silence.
Each clean-corpus entry MUST carry `coverage`: concrete counts proving the gate
actually exercised the channels it polices (files scanned, invariants checked,
writers/annotations found, etc.). A clean run with `coverage: {}` or all-zero
coverage on a corpus known to contain the artifact class the gate polices is
not a passing clean-corpus run — it's an unexercised no-op wearing a green
checkmark.

### Authority boundary

The record states, in plain language, exactly what passing validation buys:
`proves` (the specific claim demonstrated), `artifact` (what kind of thing was
scanned — a git worktree of tracked source, a running app, an epic doc tree),
and `assumptions` (the boundary conditions under which the proof holds — scope
exclusions, metadata prerequisites, known blind spots). **Promoting a gate to
`--gate` never grants it authority beyond this statement.** A gate proven to
catch stripe-plan writers in Go/Mongo shipped code says nothing about a
Postgres-only repo unless the assumptions say so.

## Recording results

Results are appended to the **existing ratchet journal** — its hash chain is
already the tamper-evident provenance mechanism (`docs/ratchet.md`); this
protocol reuses it rather than inventing a second one. **No signing or DSSE**
— that is explicitly deferred until an external party requires attestations
beyond an append-only hash chain inside the repo's own trust boundary.

```bash
python3 "$CW_HOME/scripts/ratchet.py" record --repo "$REPO_HOSTING_THE_GATE" \
  --event gate-validation --ref check_single_writer --merged \
  --notes "seeded-defect + clean-corpus trials passed; see docs/quality/validation/check_single_writer.json"
```

The journal lives beside the validation dir
(`docs/quality/ratchet-journal.jsonl`, sibling of `docs/quality/validation/`).
The record's `ratchet_record_id` field names the resulting journal entry
(`rec-NNNNN`), and `check_gate_validation.py` **verifies** the cross-reference:
the id must exist in a hash-chain-verified journal, in a `gate-validation`
event whose `ref` names this gate. A record without that corroboration — or a
journal whose chain doesn't verify — has no provenance and fails.

## The gate-of-gates: `scripts/check_gate_validation.py`

```bash
python3 "$CW_HOME/scripts/check_gate_validation.py" check_single_writer \
  --validation-dir "$CW_HOME/docs/quality/validation"
```

Multiple gate names may be passed in one invocation (chief-wiggum#323) — each
is checked against its own `<gate>.json` record, but the shared ratchet
journal beside `--validation-dir` is hash-chain-verified ONCE for the whole
call instead of once per gate (`/close-epic` Step 2c2 checks its three gates
this way):

```bash
python3 "$CW_HOME/scripts/check_gate_validation.py" \
  check_traceability check_single_writer ratchet \
  --validation-dir "$CW_HOME/docs/quality/validation" --format json
```

Single-gate JSON output is unchanged (the top-level object shown below);
multi-gate JSON nests each gate's report under `"gates": {"<name>": {...}}`.
`--wire`/`--unwire` remain single-gate operator acts — passing either with
more than one gate name is refused (exit 2).

Report-only by default (prints the record's status and exits 0). `--gate`
makes it block:

```bash
python3 "$CW_HOME/scripts/check_gate_validation.py" check_single_writer \
  --validation-dir "$CW_HOME/docs/quality/validation" --gate
```

Exits 1 when:
- no `<gate>.json` record exists at all,
- the record is malformed against `templates/gate-validation-record-schema.json`,
- **provenance fails** — the record's `gate` field doesn't name the gate being
  checked (a copied record grants nothing); its `scanner_version` differs from
  the gate's live `--scanner-version` output (stale — re-run the trials); or
  its `ratchet_record_id` isn't corroborated by the chain-verified ratchet
  journal beside the validation dir (see "Recording results"),
- `status != "passed"`,
- any seeded-defect trial fails **as derived**: a trial only counts when
  `result` matches `expected` (`fire`→`fired`, `no-fire`→`not-fired`) AND its
  `passed` flag agrees — a forged `passed: true` with a contradicting `result`
  fails,
- any clean-corpus run fails as derived: it needs `passed: true` AND
  `findings: 0` AND non-empty, not-all-zero `coverage`,
- a mandatory seed class lacks a genuinely-passing trial (`direct` always —
  the sanity check; `evasion-omission`, `evasion-config-indirection`,
  `evasion-sampling-gap` always; `evasion-concurrency` unless
  `concurrency_applicable: false`; `instrumentation-deleted` when
  `telemetry_dependent: true`).

**`/close-epic` refuses `--gate` for any checker lacking a passing validation
record.** Before Step 2d (traceability coverage) and Step 2e (single-writer
coverage) invoke their checkers with `--gate coverage`, `/close-epic` runs
`check_gate_validation.py --gate` for that checker first. A missing/failing
record does not silently skip the gate — it downgrades **that invocation** to
report-only for this close and surfaces a blocking finding in the close report
directing the operator to complete the protocol (or explicitly accept the risk
with the human checkpoint). This is the same "report-only until proven"
posture as `docs/gate-rollout.md`, just enforced mechanically instead of by
convention.

As of #184 every blocking-capable gate carries a record under this protocol:
`ratchet.py`, `saas_gate.py`, `ci_scaffold.py`, `quality_slop_gate.py`, and
`check_architecture.py` (the fifth gate, per ADR-fh-06 — one seed per entry in
its frozen `CHECKS` inventory) join `check_single_writer.py` and
`check_traceability.py`. Each ships a hash-derived `--scanner-version`
(`chief_wiggum.hashing.scanner_version` — INV-fh-005), and validity is always
read via `check_gate_validation.py <gate> --format json` reporting
`passing == true`, never the default exit code (INV-fh-003). The two gates with
non-deterministic live targets pin **fixture harnesses** instead (CTR-fh-044):
`saas_gate` a scripted local HTTP fixture server
(`tests/fixtures/gate_validation/saas_gate_clean/`), `quality_slop_gate`
recorded band files (`tests/fixtures/gate_validation/quality_slop_gate_clean/`)
fed to its pure verdict functions — a record validated against a prod URL or a
live AI band could never be re-verified.

## Auto-demotion: a blocking gate's record going stale (chief-wiggum#198)

The demotion rule below fires on a **production escape**. A gate can also
lose blocking authority with no escape at all — its validation record simply
rotted while the gate was still wired `--gate`: a scanner edit bumped
`--scanner-version` out from under it, the ratchet journal's hash chain broke,
or the record was deleted/regressed to `status != "passed"`. `INV-fh-003` ("no
blocking without a passing record") already made `check_gate_validation`
report `passing == false` in this case; #198 closed the remaining gap — the
system must not just report `false`, it must actively **track and surface**
that a gate that WAS blocking no longer is.

**Blocking authority is a journaled fact, not a file.** Whether a gate is
wired `--gate` is recorded as a `gate-authority` event in the **ratchet hash
chain** — the same tamper-evident ledger the ratchet already owns — not in a
loose `<gate>.authority.json` sidecar. A bare mutable file would itself be the
forgeable trust record this whole protocol exists to eliminate: anyone could
drop `{"authority": "blocking"}` and manufacture a false demotion. So:

- `check_gate_validation.py <gate> --wire` appends a `gate-authority` /
  `details: "wire"` event (via `ratchet.append_authority_event`) **only** when
  the record currently passes — a non-passing `--wire` never journals a wire
  and can never reach `blocking` (INV-fh-003). `--unwire` appends a `details:
  "unwire"` event.
- "Is this gate currently blocking?" is read back from those events over the
  **verified chain prefix** (`ratchet.last_authority_action`): the last
  `gate-authority` event for the gate is `wire` (not a later `unwire`).
  Crucially, this read tolerates a *later* chain break — the wire event lives
  in the still-valid prefix — so "it was blocking" survives exactly the
  staleness (a broken chain) that must trigger the demotion.

The **current-blocking verdict** is then simply: the last authority event is
`wire` **AND** `check()` reports `passing == true` right now.

- **Journaled-wired + record goes stale or missing/invalid** → demoted
  (fail-to-report-only, ADR-fh-04); emits the GENERIC `DEMOTION` via
  `factory_log.emit_stale_demotion(gate, reason,
  previous_authority="blocking")`, `reason` `"stale"` (scanner_version /
  journal-chain drift, otherwise clean) or `"record_missing"` (missing /
  schema-invalid / failed) — never `emit_demotion`, which needs a `seed_class`
  this path never has (nothing escaped; the record itself rotted). Because
  "was wired" comes from the journal, the demotion fires even when the CURRENT
  record or chain is the thing that broke — the failure a fail-closed sidecar
  masked.
- **Not journaled-wired + record goes stale/invalid** → `report_only` (or
  `unknown` with no record) — no demotion, nothing was blocking.
- **`--unwire`** is the clean voluntary edge only when the record still passes
  (→ `validated`); un-wiring a gate whose record has ALSO gone bad still
  surfaces + emits the demotion first (read from the pre-unwire journal), so
  un-wiring can never mask it.

Because authority comes ONLY from journaled wire events in the verified chain,
a hand-written file asserts nothing, and no ad-hoc/plain check, refused
non-passing `--wire`, or missing-gate op writes any trust-bearing state — only
operator `--wire`/`--unwire` append journal events.

The actual enforcement point stays exactly where it already was: a workflow
only passes `--gate coverage` onward when `check_gate_validation.py --gate`
exits 0, so a demoted gate is already refused blocking authority by that
existing guard (INV-fh-003) — the **sole** INV-fh-003 enforcement, independent
of any authority record. The journaled-authority layer's job is detection,
telemetry, and surfacing the demotion — not re-implementing the refusal.

**Scope (chief-wiggum#198).** This implements the *detection + emission* of
stale-while-blocking auto-demotion — IT-fh-06's core assertion. The richer
persistent lifecycle-management the model also sketches (an explicit `demoted`
resting state, a two-step `demoted → validated → blocking` recovery handshake)
is deferred: it needs a writable authority store, and every such store is
either forgeable (a file) or would force trust-writes on plain report-only
checks — both rejected in review. Recovery is simply "re-author the record,
then `--wire` again"; because "was wired" is read from journaled events (not
by matching the wire event's rid to the record's), a re-derived record with a
brand-new `ratchet_record_id` recovers cleanly.

```bash
python3 "$CW_HOME/scripts/check_gate_validation.py" ratchet \
  --validation-dir "$CW_HOME/docs/quality/validation" --wire   # first promotion
# ... later, after a scanner edit bumps ratchet's --scanner-version ...
python3 "$CW_HOME/scripts/check_gate_validation.py" ratchet \
  --validation-dir "$CW_HOME/docs/quality/validation" --format json
# {"passing": false, ..., "authority": {"previous_state": "blocking",
#  "new_state": "demoted", "demoted": true, "demotion_reason": "stale",
#  "previous_authority": "blocking", "instruction": "DEMOTE ratchet ..."}}
```

## Demotion: an escape a seed class should have caught

The live confusion matrix (`factory_log.py`'s `gate`/`escape` events,
`docs/factory-telemetry.md`) already measures recall — `caught / (caught +
escaped)`. This protocol adds a **demotion rule** on top of it: if a real,
production escape is logged against a gate (`missed_by`) **and** tagged with
the `seed_class` it resembles, and that gate's validation record certifies it
passed a trial of exactly that seed class, the validation was **wrong about
production recall** — not a one-off miss to shrug off.

```bash
python3 "$CW_HOME/scripts/factory_log.py" bug --repo acme/app \
  --summary "reset endpoint leaks account existence via timing" --severity high \
  --missed-by check_single_writer --seed-class evasion-omission \
  --found-in close-epic-review --ticket 42
```

When `--seed-class` matches a class the named gate's validation record
(`--validation-dir`, default: chief-wiggum's own `docs/quality/validation/`)
certified as **caught** — a trial with `expected: "fire"`, `result: "fired"`,
`passed: true` — `factory_log.py` prints a **DEMOTION** instruction to stderr,
writes the `seed_class` into the escape event, and emits a `demotion`
telemetry event. A passing `expected: "no-fire"` trial certifies a documented
NON-coverage boundary (e.g. a sampling-gap seed proving `vendor/` is out of
scope); an escape through that boundary is consistent with the record's
authority statement and does **not** demote:

1. **Revert the gate to report-only** — drop `--gate`/`--gate coverage` from
   its workflow wiring (`/architect`, `/close-epic`) until re-validated.
2. **File a tracking ticket** to re-derive and re-run that seed class — the
   seed as authored did not represent the real evasion technique that
   actually shipped, so the seed itself (not just the gate) needs revision.

This mirrors "quality ratchets, never slides" (CLAUDE.md): a gate's blocking
authority is a high-water mark too, and a demonstrated production miss of a
*validated* seed class is exactly the kind of regression that must move the
mark back down, not get logged and forgotten.

## The designer: `scripts/gate_validation_designer.py` (chief-wiggum#218)

The deferred-rigor trigger (">5 validated gates") fired at 7 records, so the
meta-tool this doc deferred now exists — as an **auditor of the hand-authored
records**, not a generator that invents seeds. It is **report-only ALWAYS**
(every subcommand exits 0): the designer proposes, never blocks. Per
`docs/gate-rollout.md` it must earn any blocking authority via its own
validation record, which it does not yet have.

```bash
python3 "$CW_HOME/scripts/gate_validation_designer.py" audit --all   # per-record audit
python3 "$CW_HOME/scripts/gate_validation_designer.py" matrix        # one-screen table
python3 "$CW_HOME/scripts/gate_validation_designer.py" escapes       # independent intake
python3 "$CW_HOME/scripts/gate_validation_designer.py" extract-seeds <gate>
python3 "$CW_HOME/scripts/gate_validation_designer.py" mutate <gate> --max-mutants 20
```

- **`audit [<gate>|--all]`** reads each record + authority-boundary statement,
  proposes the mandatory seed-class matrix (direct + the evasion trio +
  concurrency-where-applicable + instrumentation-deleted-where-telemetry-
  dependent), and flags: mandatory classes with no genuinely-passing trial;
  trials whose `seed_id` has no re-executable entry in the retroactive suite
  (`tests/test_gate_validation_retroactive.py` — a seed re-executed in a
  companion suite, e.g. `test_saas_gate.py`, is located and reported as
  informational, not flagged; a seed counts as re-executable only when it
  appears as a quote-delimited string literal — a bare or comment mention is
  classified `mention-only:<file>` and flagged as missing); missing
  applicability declarations (a record with no `telemetry_dependent` key, like
  one with `concurrency_applicable: false` but no note, gets
  `n/a-unjustified`, not a silent pass); authority-boundary claims that name a limit
  but have no no-fire trial proving the boundary (an **honest heuristic** —
  keyword overlap, every match labeled proven-confident/proven-uncertain and
  possibly wrong in both directions); clean-corpus runs whose coverage
  evidence is missing or all-zero (a no-op wearing a green checkmark); and
  drift between the record's trials and its seeds file.
- **`matrix`** prints the gates × seed-classes coverage table — trial present
  / MISSING / FAILING / n-a-with-justification / n-a-unjustified — the
  one-screen audit surface.
- **`escapes [<gate>]`** is the **independent escape intake** (the settled
  #218 note, refuter #18-20): it reads ONLY the factory log's `escape` events
  (`factory_log.py bug --missed-by <gate> --seed-class ...`) and the raw
  records — never the designer's own proposals — and classifies each escape:
  a seed class the record certified **caught** → prints the DEMOTION
  instruction (revert to report-only + ticket to re-derive the seed class,
  per "Demotion" above); a certified `no-fire` boundary → consistent with the
  authority statement, no demotion, stated; an uncertified class or an
  untagged escape → surfaced as such. A class certified BOTH caught and
  no-fire still demotes (conservative, parity with `factory_log`) but carries
  an explicit caveat: the event cannot distinguish the path — confirm the
  escape traversed the certified-caught scenario before executing the
  demotion.
- **`extract-seeds <gate>|--all`** materializes the record's trials into
  `docs/quality/validation/seeds/<gate>.seeds.json` — **seeds versioned
  separately from gate code** made concrete: the seeds file carries
  `seed_id`/`seed_class`/`seed_version`/corpus ref/corpus digest/expected
  outcome and never moves with `scanner_version`. It is a derived,
  committed artifact: **re-authoring a record means re-running
  `extract-seeds` in the same change** — `audit` reports record-vs-seeds
  drift otherwise, and `tests/test_gate_validation_designer.py` pins the
  shipped seeds files byte-for-byte against regeneration. The seeds files
  live in the ratchet-protected pathset (`docs/quality/**`): a branch
  touching them parks for human review, so regenerate only alongside the
  record change that motivates it (the CLI prints this reminder after
  writing).
- **`mutate <gate>`** is the best-effort mutation-testing leg: runs `mutmut`
  (when installed — it is NOT a project dependency; absent means
  skipped-with-instructions, never silent) scoped to the gate's script file
  with the gate's own unit tests as the runner. A mutant that **survives**
  the gate's tests is detection logic no seed pins — each survivor is
  proposed as a new seed-class candidate. Runtime is bounded:
  `--max-mutants × --per-mutant-seconds` (defaults 20 × 30s) wall-time on
  the run, and the candidate list is capped at `--max-mutants`. A `mutmut
  run` that exits nonzero is reported as **failed** with the stderr tail —
  no mutation signal, never presented as a clean zero-survivor result. The
  flags target the mutmut 2.x interface; 3.x moved to config-file setup —
  verify your mutmut major version.

**Promotion path (giving it teeth):** if a designer finding class proves
precise in practice, the path is the same as every gate's — author a
validation record for `gate_validation_designer` itself (seeded-defect trials
per this protocol: e.g. inject a record missing a mandatory class and prove
the audit fires; inject an all-zero coverage clean run; etc.), journal it,
and only then wire any blocking behavior. Until then its findings are
operator scrutiny cues, exactly like a new gate's report-only phase.

## Retroactive validation

`check_single_writer.py` and `check_traceability.py` predate this doctrine —
they were wired as blockers under the older, prose-only `gate-rollout.md` rule.
#168 completed retroactive validation records for both (seeded-defect trials
including all mandatory evasion classes, clean-corpus runs with coverage
evidence, authority boundary statements) against the fixture corpora under
`tests/fixtures/gate_validation/`. The records ship at
`docs/quality/validation/check_single_writer.json` and
`docs/quality/validation/check_traceability.json`, journaled as `rec-00001` /
`rec-00002` in `docs/quality/ratchet-journal.jsonl`; each trial's `sha` is a
content digest of its fixture corpus (`check_gate_validation.corpus_digest`).
`tests/test_gate_validation_retroactive.py` re-executes every trial by
`seed_id` and re-derives the digests and scanner versions, so any drift
between the shipped records and the gates' live behavior — a renamed trial, a
changed corpus, a changed scanner — fails the suite.

## Re-running trials: `revalidate` (chief-wiggum#410)

Bumping `scanner_version` alone does not revalidate a gate — the seeded trials
must be re-run and the record re-authored. For a gate whose trials are
mechanically replayable, that is one command:

```bash
python3 scripts/gate_validation_designer.py revalidate quality_slop_gate
python3 scripts/gate_validation_designer.py revalidate quality_slop_gate --check   # report only
```

It replays every seed in `<gate>.seeds.json` against the gate's real verdict
path, recomputes the clean-corpus coverage from that run, derives the corpus
digest via `check_gate_validation.corpus_digest`, and re-authors the record.

**It refuses to write when anything fails** — a failing trial, a replay that
raises, findings on the clean corpus, or all-zero coverage. A tool that
re-authored a record whose trials had regressed would launder a broken gate
into a green one, which is worse than doing it by hand.

Refusing to write is safe rather than silent: the record stays stale, and
`check_gate_validation.py` (the blocking checker) fails on a stale record. The
designer itself stays report-only and exits 0 always, per `docs/gate-rollout.md`.

### Implementing the protocol for a gate

A gate opts in by exposing two functions; the designer refuses by name for any
gate that does not:

```python
SEED_FIXTURES: dict[str, tuple[str, bool]]   # seed_id -> (fixture, variant flag)

def replay_seeded_trial(seed: dict) -> str:  # "fired" | "not-fired"
    ...

def replay_clean_corpus() -> dict:           # {"findings", "coverage", "passed", "repo"}
    ...
```

The gate owns this, not the tool, so the generic runner never learns
gate-specific fixtures. `quality_slop_gate` implements it today.

**Not every gate should.** A gate whose trials need a live repo, a network
call, or human judgement must stay manual — the refusal names the gate and says
why, rather than half-automating something that cannot be replayed honestly.

### Why not narrow the hash instead

`quality_slop_gate._scanner_version()` hashes the `quality/` engine modules, so
any change to any engine invalidates its record. That is the CTR-fh-041
dep-completeness doctrine working: the banding genuinely depends on those
engines' output shapes, and the hash is what makes the staleness visible.
Narrowing it would hide a real dependency. The problem was the cost of
responding to the signal, not the signal.
