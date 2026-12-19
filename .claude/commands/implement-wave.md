# Implement Wave - Parallel Epic Implementation

Takes an epic and implements all its tickets in dependency-ordered waves. Tickets within a wave have no interdependencies and run as parallel workers, each in its own worktree. After each wave lands, the next wave starts from an updated main.

This is the high-throughput alternative to running `/implement` sequentially per ticket. Use it when:
- The epic has 3+ tickets
- `/architect` has already run (contracts and invariants exist)
- You want maximum parallelism within dependency constraints

## Ownership

Same principles as `/implement`: you own the solution, not just the code. The validation loop is not negotiable. But here, validation happens at **two levels**:
- **Per-ticket**: Each parallel worker runs the full `/implement` loop (Steps 5-8)
- **Per-wave**: After merging a wave, the orchestrator runs integration checks before starting the next wave

## Usage
```
/implement-wave <owner/repo> --epic "<milestone name>" [--skip-browser-use] [--max-parallel <N>]
```

## Parameters
- `owner/repo`: GitHub repository in `owner/repo` format
- `--epic`: The milestone name (e.g., `"Epic: Order Lifecycle"`)
- `--skip-browser-use`: Skip browser-use validation on all tickets
- `--max-parallel`: Maximum concurrent implementations (default: 2). Limits API rate pressure. Each ticket spawns 3-4 AI consultations, so `--max-parallel 2` means up to 8 concurrent API calls. Users with high-tier API access can increase to 3 or more.

## Workflow

### Step 1: Resolve paths and load epic context

Keep the machine awake where the tool exists (kill `$CAFFEINATE_PID` on exit):
```bash
command -v caffeinate >/dev/null && { caffeinate -ims & CAFFEINATE_PID=$!; }
```

```bash
CW_HOME="${CHIEF_WIGGUM_HOME:-$HOME/repos/chief-wiggum}"
CW_HOME=$(python3 "$CW_HOME/scripts/env.py" home)
# Pinned interpreter (chief-wiggum#374).
CW_PY=$(python3 "$CW_HOME/scripts/env.py" python) || CW_PY=python3
# One tested call resolves CW_HOME, CW_TMP, TARGET_REPO, DEFAULT_BRANCH, EPIC_SLUG, EPIC_DIR.
# Capture first and check status so a resolver failure aborts cleanly.
CW_CTX=$("${CW_PY:-python3}" "$CW_HOME/scripts/workflow_context.py" "$owner_repo" --epic "$epic_name" --shell) || {
  echo "workflow_context failed for $owner_repo" >&2; exit 1; }
eval "$CW_CTX"

# Per-ticket implementation costing (docs/ticket-cost.md, chief-wiggum#345): every
# worker sets this itself too, but exporting it here means anything this wave
# script consults directly (outside a worker's own /implement Step 1) is metered.
export CW_TELEMETRY=1
# Wave-level catch-up ingest: fold in Claude Code turns from BEFORE this wave
# starts, so no worker's Step-11 slice has to recover them by cwd+window alone.
"${CW_PY:-python3}" "$CW_HOME/scripts/factory_log.py" ingest-claude-transcripts --since-days 7 || true
```

`$EPIC_DIR/` holds this epic's artifacts:
- `contracts.md` — REQUIRES/ENSURES
- `state-machines.md` — valid transitions
- `invariants.md` — cross-cutting rules
- `traceability.md` — AC to test mapping

**Do NOT read these into your own context here (#333).** Confirm they EXIST (below) and stop there — a full context-load of these four docs at Step 1, only to re-derive the same facts per-file via `code_query.py` in Steps 4/6/8 (and again inside every worker's own `/implement` Step 1), is exactly the redundancy #333 removes. `code_query.py`'s doctrine ("a locator, not a content store") applies here just as it does in `/implement`.

**If epic artifacts don't exist, STOP.** Run `/architect` first. Wave implementation without contracts is unsafe — parallel tickets will diverge on design decisions.

**Direction gate: stop verdicts and open questions bind.** One product ran 19 days and 75 tickets past its own `stop_expanding` evaluation, then resumed its old queue on a general "go" while a re-scope question sat unanswered for a week. Both times the prose said to honour the verdict. This check is the mechanism instead:
```bash
"${CW_PY:-python3}" "$CW_HOME/scripts/direction_gate.py" check --repo "$TARGET_REPO" --epic "$EPIC_SLUG" --action wave
```
It exits 1 while any stop verdict or open operator question is recorded for this epic or the whole product, or while the epic has no acceptable reality probe (`$EPIC_DIR/reality-probe.md`, written by `/architect`). **On exit 1, STOP the wave.** Relay each blocked item to the operator verbatim, including the question text and the `rule` command it prints, and end the turn. Do not plan waves, start any implementation or file tickets in the meantime.

- **Only the operator clears it.** `direction_gate.py rule` refuses without an interactive terminal, so you cannot run it yourself, and you must not try (no pty tricks, no editing `docs/direction/rulings.jsonl`; the ledger is hash-chained and a ratchet-protected path). Hand the operator the printed command to run in their own terminal.
- **Silence is not a yes, and neither is a generic go.** "keep going", "go", "continue", "carry on" or a fresh `/implement-wave` invocation does **not** answer an open question. Only a recorded ruling does. If the operator says something like that while a question is open, repeat the question and the command; do not resume.
- **Record a stop the moment one exists.** When an evaluation, a council, or your own analysis concludes stop / narrow / freeze / re-scope for this epic or product, record it before doing anything else, then stop:
  ```bash
  "${CW_PY:-python3}" "$CW_HOME/scripts/direction_gate.py" stop --repo "$TARGET_REPO" --epic "$EPIC_SLUG" \
    --verdict "<verdict, quoted>" --source evaluation|council|orchestrator --evidence "<path or URL>"
  ```
  Use `--product` instead of `--epic` when the verdict is about the whole product.
- **Record every direction question you raise** to the operator (re-scope, freeze, change of milestone, "is this still worth building?") as an open ruling, so it blocks until answered:
  ```bash
  "${CW_PY:-python3}" "$CW_HOME/scripts/direction_gate.py" ask --repo "$TARGET_REPO" --epic "$EPIC_SLUG" \
    --question "<the question, as asked>" --evidence "<path to the analysis>"
  ```

**Build the artifact inventory** — one tested pass that discovers prose/model/design artifacts, sets `HAS_FORMAL_MODELS`/`HAS_UI_SPEC`/`HAS_TRANSITION_MAP`, validates model JSON, and runs the unresolved-marker scan:

```bash
"${CW_PY:-python3}" "$CW_HOME/scripts/epic_inventory.py" "$TARGET_REPO" --epic-slug "$EPIC_SLUG" \
  ${EPIC_DIR:+--epic-dir "$EPIC_DIR"} > "$CW_TMP/inventory.json"
# Tickets gated by unresolved markers, as a comma-separated list for the planner.
BLOCKED_TICKETS=$(jq -r '.blocked_tickets | join(",")' "$CW_TMP/inventory.json")
HAS_FORMAL_MODELS=$(jq -r '.flags.HAS_FORMAL_MODELS' "$CW_TMP/inventory.json")
```
`.flags.HAS_EPIC` existing (checked below) is what proves these files are present — that boolean, not a Read of the files, is Step 1's job. When `$HAS_FORMAL_MODELS == true`, every later step reaches the epic's facts via `code_query.py` (`orient`/`contract`/`state`/`show`); when it's `false` (prose-only epic), the first step that actually needs epic constraints (Step 4's approach-prompt assembly, per ticket, inside each worker) reads the relevant prose sections then — never eagerly here, and never once per ticket for facts every ticket in the epic shares.

If `.flags.HAS_EPIC` is false, **STOP** (no contracts) — every wave run is always inside a named epic (`--epic` is required), so here `HAS_EPIC: false` always means `epic_status: missing` (chief-wiggum#286), never the standalone-ticket case `/implement` also has to consider. Each unresolved finding carries the tickets it blocks (from `derived_from` provenance); tickets in `blocked_tickets` must NOT be implemented on a guess — they are passed to the planner in Step 2 and re-checked in Step 4.

### Step 2: Build the wave plan

Fetch **all** tickets in the epic milestone (both open and closed — closed tickets satisfy dependents and must be passed to the planner so it can mark them done rather than schedule them):

```bash
# Full epic issue list, and the closed subset.
# Through the tracker interface (docs/tracker.md), never `gh` directly.
EPIC_ISSUES=$("${CW_PY:-python3}" "$CW_HOME/scripts/tracker.py" --repo-root "$TARGET_REPO" list "$owner_repo" --epic "$epic_name" --state all --numbers)
CLOSED_ISSUES=$("${CW_PY:-python3}" "$CW_HOME/scripts/tracker.py" --repo-root "$TARGET_REPO" list "$owner_repo" --epic "$epic_name" --state closed --numbers)
# Tickets gated by Step 1's unresolved-marker scan (comma-separated issue numbers).
BLOCKED_TICKETS="${BLOCKED_TICKETS:-}"
```

Parse the dependency graph from the milestone description. `/plan-epic` writes a machine-readable `<!-- DEPENDENCIES -->` block:

```html
<!-- DEPENDENCIES
#42: []
#43: [#42]
#44: [#43]
#45: [#43]
#46: [#42]
-->
```

Parse the block into an adjacency list with the tested helper (no brittle inline parsing):

```bash
"${CW_PY:-python3}" "$CW_HOME/scripts/epic_metadata.py" deps "$owner_repo" --milestone "$epic_name"
```

This emits JSON like:
```json
{ "edges": { "42": [], "43": [42], "44": [43] }, "warnings": [], "has_block": true }
```
where `edges[N]` lists the issues `#N` depends on. Malformed lines and a missing
milestone surface in `warnings` rather than crashing.

**If `has_block` is false** (the DEPENDENCIES block is missing), fall back to parsing `depends on #N` annotations from the implementation order in the milestone description or issue bodies. Warn the user that this is less reliable and suggest re-running `/plan-epic` to add structured metadata.

Compute the wave plan with the tested planner instead of sorting by hand. Feed it the dependency edges, the full epic issue list, the already-closed issues, and the tickets gated by the Step 1 unresolved scan (`blocked_tickets`):

```bash
"${CW_PY:-python3}" "$CW_HOME/scripts/epic_metadata.py" deps "$owner_repo" --milestone "$epic_name" > "$CW_TMP/deps.json"
"${CW_PY:-python3}" "$CW_HOME/scripts/plan_waves.py" \
  --deps-json "$CW_TMP/deps.json" \
  --issues "$EPIC_ISSUES" \
  --closed "$CLOSED_ISSUES" \
  --gated "$BLOCKED_TICKETS" \
  --markdown
```

The planner emits dependency-ordered `waves` (each a batch of tickets with no unmet dependencies, safe to run in parallel), plus `gated` (held back), `skipped` (already closed), `integration_risks`, and per-ticket `gate_reasons`. It **exits non-zero on a dependency cycle** — stop and fix the graph before building anything. Transitive gating is built in: gating a ticket holds back everything that (transitively) depends on it.

The planner also surfaces **integration risks** — shared dependencies (diamonds / fan-out). Flag these for the merge step.

**Apply the unresolved-unknowns gate.** For each ticket in `blocked_tickets` (from Step 1's scan):
1. First try to **resolve the unknown now** — introspect the real schema, read the source repo, check the external service. Many "unknowns" are 10 minutes of research. If resolved: update the artifact (remove the marker, cite the source), commit, and un-gate the ticket.
2. If the unknown needs the user (credentials, a client answer, a business decision): mark the ticket **GATED** in the wave plan with a one-line "resolve X first" reason, and move it (plus its transitive dependents) to a later wave or out of the plan.
3. Never launch a GATED ticket on a guessed value. A placeholder that ships is a production incident with a delay timer.

Present the wave plan to the user:

```markdown
## Wave Plan: [Epic Name]

### Wave 1 (parallel)
- #42 - Define order data model (S)
- #45 - Order notifications (S)

### Wave 2 (parallel, after Wave 1 merges)
- #43 - Order API endpoints (M) — depends on #42
- #46 - Order customer portal (L) — depends on #42

### Wave 3 (parallel, after Wave 2 merges)
- #44 - Order admin UI (M) — depends on #43
  ⚠️ Integration risk: shares OrderList component with #46 (Wave 2)

### Gated (unresolved unknowns — not scheduled)
- #47 - Revenue rollup query — ⛔ GATED: contracts.json carries "TBD: confirm orders_daily column names against dbt model" — resolve before implementing

### Estimated timeline
- Waves: 3
- Max tickets per wave: 2
- Total tickets: 5
```

**CHECKPOINT**: Ask the user to confirm the wave plan. They may want to adjust (move a ticket between waves, split a wave, etc.). Confirming the plan is not a ruling on an open direction question; Step 1's gate must already be clear.

### Step 3: Pre-flight checks

Before launching any implementation, verify all tools are working:

```bash
# Verify every role's providers (the roster comes from config/providers.json, never a hardcoded list)
"${CW_PY:-python3}" "$CW_HOME/scripts/provider_preflight.py" --human --usage \
  --role explorer --role reviewer --role implementer

# Verify target repo is clean and on default branch
cd "$TARGET_REPO"
git checkout "$DEFAULT_BRANCH"
git pull --ff-only
# Guard: main must be on the default branch with a clean tree. Catches an isolation
# LEAK from a previous run — a worker that ran `git checkout` in the main checkout
# instead of its worktree leaves main on a feature branch, contaminating every base
# branched off it. Re-run this before each wave's worktree creation and before merging.
"${CW_PY:-python3}" "$CW_HOME/scripts/git_safety.py" assert-main-pristine --main "$TARGET_REPO" --default-branch "$DEFAULT_BRANCH"
```

**If any AI tool fails auth, fix it now.** Do not discover auth failures 20 minutes into a parallel wave. If the user needs to run an interactive login, tell them to run `! codex auth login` or similar.

**If `assert-main-pristine` fails, STOP** — main is on a feature branch or dirty (an isolation leak). Restore it (`git checkout "$DEFAULT_BRANCH"`, inspect/park any stray changes) before launching any wave, or every worktree will branch off a contaminated base.

**Sweep orphaned worktrees from prior runs** (#329) — no workflow ever ran `git worktree remove`, so a crashed/killed prior session can leave merged-ticket worktrees sitting in the shared checkout indefinitely. Report-only signal, never a blocker: this only removes a worktree whose branch is PROVABLY merged into `$DEFAULT_BRANCH` (`git branch --merged`) — a parked ticket's branch was never merged, so it is never touched without any separate "is this parked" bookkeeping:
```bash
"${CW_PY:-python3}" "$CW_HOME/scripts/git_safety.py" gc-worktrees --repo "$TARGET_REPO" --default-branch "$DEFAULT_BRANCH"
```

**Load amnesia context** (`$QUALITY_DIR` already resolved at Step 1, #324; if `$QUALITY_DIR/ratchet.json` exists): replay the recent ratchet journal so this session doesn't re-litigate decisions a previous wave already made (a parked ticket, an amended contract, a known-flaky suite):

```bash
"${CW_PY:-python3}" "$CW_HOME/scripts/ratchet.py" recent --repo "$TARGET_REPO" --n 5
```

### Step 4: Execute waves

For each wave, in order:

**Before launching a wave**, re-run the direction gate (`direction_gate.py check --repo $TARGET_REPO --epic $EPIC_SLUG --action wave`, the full command is in Step 1). A stop or question recorded mid-run blocks the next wave exactly like one recorded before it; on exit 1, finish collecting the current wave's workers and stop. Then re-run the unresolved scan (`check_unresolved.py "$EPIC_DIR" --format json`) — artifacts may have changed since the plan was made. Any ticket in the wave that is still blocked by an unresolved marker is held back (resolve it or defer it; never implement on a guess).

Also check for failed dependencies. If any ticket in a previous wave failed, remove all downstream dependents from the current and future waves. Recompute the wave plan with the remaining tickets. Report to the user which tickets were dropped and why:

```markdown
⚠️ Skipping #44 (depends on #43 which failed in Wave 2)
⚠️ Skipping #47 (depends on #44, transitively blocked)
Revised Wave 3: #45, #46
```

#### 4a: Generate formal test artifacts (if formal models exist)

**Before any workers run**, the orchestrator generates mechanical test artifacts from the formal models. This is deterministic — no LLM involved — and provides test scaffolding that workers adapt rather than inventing tests from scratch.

```bash
if [ "$HAS_FORMAL_MODELS" = true ]; then
  # One idempotent call generates every model-derived test artifact (test paths,
  # test plan, contract assertions, Hypothesis skeleton, guard templates) plus a
  # manifest, for whichever models exist in $MODELS_DIR.
  "${CW_PY:-python3}" "$CW_HOME/scripts/generate_formal_test_artifacts.py" "$MODELS_DIR" \
    --output "$CW_TMP/formal-test-artifacts/"
fi
```

The shared `$CW_TMP/formal-test-artifacts/formal-artifacts-manifest.json` lists the generated files; every worker in the wave adapts the same artifacts to its ticket.

These artifacts are shared across all tickets in the wave — each worker receives the same test plan and adapts the relevant portions for its ticket.

#### 4a-prime: No shared prose description of the code

Workers read the checkout itself (`code_query.py orient`, LSP, the files). The only `/architect` artifact carried into a wave is `docs/quality/hotspots.json` — committed, measured from history, not a snapshot that goes stale.

#### 4b: Launch parallel implementations

For each ticket in the current wave (up to `--max-parallel`):

1. Create a **ticket-scoped temp directory**:
   ```bash
   TICKET_TMP="$CW_TMP/$ticket_number"
   mkdir -p "$TICKET_TMP"
   ```

   On a tracker that holds claims (a task-service target, `docs/tracker.md`), claim the ticket before the worker starts. The service takes status and completion from the holder only, and a lost claim means another worker holds the ticket, so skip it this wave. GitHub holds no claims, so on GitHub this is a no-op:
   ```bash
   if "${CW_PY:-python3}" "$CW_HOME/scripts/tracker.py" --repo-root "$TARGET_REPO" capabilities "$owner_repo" | jq -e '.capabilities | index("claim")' >/dev/null; then
     "${CW_PY:-python3}" "$CW_HOME/scripts/tracker.py" --repo-root "$TARGET_REPO" claim "$owner_repo#$ticket_number" "wave-$wave_number" \
       || { echo "ticket $ticket_number is held elsewhere; skipping it this wave" >&2; continue; }
   fi
   ```

2. **Compute the shared dependency-cache plan** (#329) — `/implement`'s "symlink `node_modules`/`.venv`" rule is unsafe when `--max-parallel` tickets install concurrently (one install races a sibling's read). Point each package manager at a shared, concurrency-safe cache **store** instead, never at an installed tree (`chief_wiggum/dep_provisioning.py`):
   ```bash
   DEP_CACHE_ENV=$("${CW_PY:-python3}" "$CW_HOME/scripts/dep_cache.py" plan --worktree "<worker's worktree path>" --shell)
   ```
   Pass `$DEP_CACHE_ENV` (the `export`/`mkdir -p` lines) to the worker to `eval` before it installs dependencies. The worker still runs its own `npm install`/`pip install`/`go mod download` into its OWN `node_modules`/`.venv`/module cache — only the download/extraction cost is shared, so concurrent workers stay isolated (no shared writable install tree) while skipping the network round-trip. If no recognized ecosystem is detected, the plan is empty and the worker installs normally.

3. Launch a background **implementation worker** (contract: `docs/worker-contracts.md#implementation-worker`) — it operates in its own isolated checkout, never the main checkout, and signals completion by writing its status/diff artifacts. *Claude Code adapter:* `subagent_type: "general-purpose"`, `model: "sonnet"`, `isolation: "worktree"`, `run_in_background: true`.

   The worker prompt must include:
   - The full ticket details (title, body, acceptance criteria)
   - **The epic context, by reference, not by embedded copy (#333)**: `$EPIC_DIR`'s path, `$EPIC_SLUG`, and `$HAS_FORMAL_MODELS`. When `$HAS_FORMAL_MODELS == true`, instruct the worker to pull only what its own ticket touches via `code_query.py contract`/`state`/`orient` (each worker's own `/implement` Step 1 already does this — do not ALSO paste the full `contracts.md`/`invariants.md`/`state-machines.md`/`traceability.md` bodies into the prompt here, or every worker in the wave pays for the same unchanged documents a second time on top of what its own Step 1 already fetches). When it's `false` (prose-only epic), pass the epic doc paths and let the worker's own Step 1 read them once, per its own fallback rule.
   - `docs/quality/hotspots.json` (if present) — the one `/architect` artifact safe to carry forward: measured history, not a snapshot. Workers explore the checkout live; no shared prose description of the code is passed between them.
   - **Formal test artifacts** (if they exist): the test plan (`$CW_TMP/formal-test-artifacts/test-plan.md`), test paths (`test-paths.json`), contract assertions (`contract-assertions.md`), guard templates, and Hypothesis skeleton. Instruct the worker: "Adapt the model-derived test cases to the target repo's test framework. Each test path becomes a test case. Each invalid transition becomes a negative test. Tag model-derived tests with `// DERIVED: model` for traceability."
   - **Division of labour: workers implement, the orchestrator judges.** Three workers in a row once ran out of budget before review and floor, and handed back nothing usable. The worker runs `/implement` Steps 4-6 plus removal probes; the reviewer quorum and the floor are the orchestrator's (4c):
     - Step 4: run the `explorer` quorum on approach, reconcile into a plan of decisions
     - Steps 5+6 (one session): write failing tests — **model-derived cases as the starting point**, LLM-written tests for edge cases — commit them red, then implement to green
     - **Removal probes**: for each fix or guard the ticket claims, revert it, run the tests, and confirm at least one fails; then restore it. A fix whose removal leaves everything green has no guarding test. Write one, or report the gap. Report each probe (what was reverted, which test failed).
     - Step 9: UX sanity + design-fidelity gate for frontend tickets — render the app, capture screenshots to `$TICKET_TMP/ux-screenshots/`, review against the ui-spec design contract. Save the screenshots; the orchestrator attaches them to the wave report.
     - Step 10: Browser-use/E2E validation (unless `--skip-browser-use` was passed)
     - The worker does **not** run Step 7 (reviewer quorum) or Step 8a's full floor; it runs the tests it wrote and the ones they touch.
     - **Hand back by ~70% of budget**: committed work on the branch, test results, probe results, and what is left. A worker that runs out mid-step hands back nothing the orchestrator can use.
   - **Costing attribution** (chief-wiggum#345): if the worker's own `/implement` flow reaches its Step-11 transcript ingest, it MUST pass `--cwd-prefix "<its own worktree path>"` (never bare `--repo`) — every worker in this wave shares the same target repo, so a cwd-derived repo match alone would cross-bill a sibling ticket's spend onto this one. `ticket_cost.py actual` should get the matching `--cwd-prefix`/`--since-ts` pair for the same reason.
   - **HARD RULES**:
     - Do NOT create or merge pull requests. Return the branch name and a summary.
     - You are in a git worktree. Assert isolation with `"${CW_PY:-python3}" "$CW_HOME/scripts/git_safety.py" assert-worktree --main "$TARGET_REPO"` (it aborts if you are in the main checkout). Never operate on the main checkout.
     - **Bootstrap the guarded Git path before any other Git action**: run
       `eval "$("${CW_PY:-python3}" "$CW_HOME/scripts/git_safety.py" wave-git-env --main "$TARGET_REPO" --worktree "$PWD")"`,
       then `git status --short` to prove the shim is active. Every subsequent
       worker Git operation and child-process invocation now routes through
       `wave-git`. The guard keeps commands in this worktree and rejects active
       hooks, aliases, and config routing that could bypass the safety boundary.
     - **Never run `git stash` or access `refs/stash` directly.** The stash ref
       is shared by every sibling worktree, so a push/pop can consume another
       ticket's work. Before a planned pause, cancellation, or blocked return,
       stage only this ticket's intended files and make a worktree-local
       WIP commit on this worker's branch. Generate its AI-disclosure trailer with
       `scripts/ai_disclosure.py`; the orchestrator can squash WIP history only
       after the work is safely committed.
     - **Dependency install** (#329): `eval` the `$DEP_CACHE_ENV` lines above BEFORE running any install command, then install normally (`npm install`, `pip install`, `go mod download`, ...) into your own worktree. Do NOT symlink `node_modules`/`.venv`/a module cache from `$TARGET_REPO` or from another worker's worktree — under parallel workers that is a race, not a speedup.
     - Write all temp files to `$TICKET_TMP/` (pass the path explicitly).
     - If you encounter a blocking error after 3 retries, report it and stop — do not silently skip steps.
     - Do NOT run `gh pr create`, `gh pr merge`, or `git push`. The orchestrator handles all of this.
   - The target repo path and default branch name
   - Instructions to report back: branch name, test results, removal-probe results, what is left undone, any issues

4. If the wave has more tickets than `--max-parallel`, queue the excess. As each worker completes, launch the next queued ticket.

**Worker timeout**: If a worker has not completed after **3 hours**, consider it hung. Implementation workers run the full /implement loop internally (AI consultations, TDD, review, validation) which legitimately takes 60-120 minutes per ticket. Only after the 3-hour mark should you log a warning, note the ticket as failed for this wave, and proceed with collecting results from completed agents. The hung ticket can be retried in a later wave or handled manually with `/implement`.

**While workers run**, the orchestrator waits for each worker's completion signal — its output/status artifact appearing at the agreed path (see `docs/worker-contracts.md` → completion signalling). *Claude Code adapter:* a background Agent's task-notification fires when a worker finishes; treat it as the "artifact is ready" signal, not the contract itself.

#### 4c: Collect and verify results

As each worker in the wave completes, collect:
- **Branch name** and worktree path
- **Test results**: did the full suite pass?
- **Removal probes**: which fixes were reverted, and which test failed for each
- **Issues**: any blockers or unresolved items?

If a worker reports failure:
- **Test failures**: Attempt to diagnose. If it's a real issue, flag it. If it's a flaky test or pre-existing failure, note it.
- **Blocking errors**: Log the error. The ticket may need to be moved to a later wave or handled manually.
- **Timeout**: The worker may still be running. Check its status before declaring failure.

Do not proceed to the merge step until ALL workers in the wave have completed (successfully or with documented failures).

**Rogue PR detection**: After all workers complete, check for unauthorized PRs:
```bash
gh pr list --repo "$owner_repo" --state open --limit 10 --json number,title,author,headRefName
```
If any PRs were created by a worker during this wave (matching ticket branch names), close them with a comment explaining the orchestrator handles PR creation. Warn the user.

**Orchestrator independent verification**: For each successfully completed ticket, the orchestrator must independently verify (not just trust the worker's report):
1. Check out the ticket's branch in its worktree
2. **Verify the worker's structured test evidence instead of re-running the suite** (chief-wiggum#322) — its `/implement` Step 8 wrote `$CW_TMP/$ticket_number/verify.json` (exit code, report path, junit cases). Distrust targets the worker's narrative, not this artifact. Reuse it only when it is fresh (written at or after the branch's last commit) and actually ran the test profile:
   ```bash
   VERIFY_JSON="$CW_TMP/$ticket_number/verify.json"
   REUSE_OK=false
   if [ -f "$VERIFY_JSON" ]; then
     LAST_COMMIT_TS=$(git -C "$worktree" log -1 --format=%ct)
     VERIFY_TS=$("${CW_PY:-python3}" -c "import os,sys; print(int(os.path.getmtime(sys.argv[1])))" "$VERIFY_JSON")
     TEST_STEPS=$(jq '[.steps[] | select(.profile=="test")] | length' "$VERIFY_JSON")
     if [ "$VERIFY_TS" -ge "$LAST_COMMIT_TS" ] && [ "$(jq .ok "$VERIFY_JSON")" = "true" ] && [ "$TEST_STEPS" != "0" ]; then
       REUSE_OK=true
     fi
   fi
   if [ "$REUSE_OK" = "true" ]; then
     echo "reusing #$ticket_number's own verify.json (fresh, ok, $TEST_STEPS test step(s)) — skipping a redundant re-run"
   else
     echo "no fresh/ok verify.json for #$ticket_number — falling back to a full re-run"
     "${CW_PY:-python3}" "$CW_HOME/scripts/run_verification.py" --repo "$worktree" --profile test,lint,build --json > "$VERIFY_JSON"
   fi
   ```
   The fallback re-run is never skipped when the artifact is missing, stale (older than the branch's last commit — e.g. the worker amended after verifying), or reports a non-passing/empty result; only a genuinely fresh, green, non-empty artifact is reused.
3. Run linting (covered by the same `verify.json` when reused; run `golangci-lint run ./...` / `npx eslint` directly on the fallback path)
4. Verify the branch has the expected commits
5. **Protected-path guard** (if `$QUALITY_DIR/ratchet.json` exists — `$QUALITY_DIR` already resolved at Step 1, #324; see `docs/ratchet.md`) — workers must not move their own goalposts. Check the worker's diff against the protected pathset (contracts, invariants, integration-test specs, formal models, ratchet state):
   ```bash
   "${CW_PY:-python3}" "$CW_HOME/scripts/ratchet.py" protected --repo "$worktree" --base "origin/$DEFAULT_BRANCH"
   ```
   If it exits non-zero, **park the ticket**: do NOT merge it this wave. Surface the touched files and the diff to the user — a worker editing a contract to make its implementation pass is exactly what this guard exists to catch. If the user approves the contract change, journal it with `ratchet.py record --amend/--retire` and re-admit the ticket next wave.
6. **For frontend tickets**: verify screenshots exist in `$TICKET_TMP/ux-screenshots/` and LOOK at them. A worker reporting "design review passed" without screenshots is a worker that skipped the gate. If the epic has a design contract and the screenshots show default-theme output, the ticket is not done.

7. **Reviewer quorum (orchestrator-run).** Workers do not review their own work (4b). For each ticket, run `/implement` Step 7 against the ticket's worktree (`run_review.py --worktree "$worktree" --base "$DEFAULT_BRANCH" --output-dir "$CW_TMP/$ticket_number/reviews" ...`), then apply its findings per Step 8b, in the background while other tickets verify. Cap it at one review round, plus one more on a fix for a genuine defect.
8. **Check the removal probes.** A claimed fix with no probe, or whose probe left every test green, is not done; send it back, or write the guarding test before merging.

This is the same principle as `/implement` Step 8 — the orchestrator is the quality gate, not the worker.

#### 4d: Merge wave to a staging branch

**Do NOT merge directly to the default branch.** Use a staging branch so the integration check (4d) runs before anything is pushed.

**Acquire the wave lock first.** `$TARGET_REPO` is the SHARED target-repo cache checkout (`~/.chief-wiggum/repos/<owner>/<repo>`) — a second concurrent `/implement-wave` orchestrator against the same repo would otherwise `cd` into this exact checkout and merge/promote at the same time (chief-wiggum#245: confirmed live, a second wave's staging merge collided mid-conflict with a first wave's in-flight one, caught only after the fact by `assert-main-pristine`). Acquire an advisory per-repo lock BEFORE creating the staging branch, and hold it through 4g:

```bash
SESSION_ID=$(basename "$CW_TMP")
# Fails LOUDLY on contention (never silently shares the checkout) — prints who
# holds it (session id, pid, acquired-at) so the operator can tell this is a
# collision, not a bug. Poll with a visible message rather than hard-failing:
# a second wave's staging/promote phase is normally short-lived.
until "${CW_PY:-python3}" "$CW_HOME/scripts/wave_lock.py" acquire --repo "$TARGET_REPO" --session "$SESSION_ID" --wave "$wave_number"; do
  echo "Waiting for the wave lock on $TARGET_REPO (held by another /implement-wave run)..." >&2
  "${CW_PY:-python3}" "$CW_HOME/scripts/wave_lock.py" status --repo "$TARGET_REPO" >&2
  sleep 30
done
```

**Cross-epic promote-ordering hazard**: if this repo has another `/implement-wave` run in flight for a DIFFERENT epic, check whether either epic's wave deletes an interface the other's branches were written against. The wave built against the OLDER interface must promote first (or be rebased knowingly onto the newer one) — the lock only serializes the staging/promote phase, it does not resolve which epic's semantics should win. Surface this to the user rather than guessing.

1. **Create a staging branch** from the current default branch:
   ```bash
   cd "$TARGET_REPO"
   git checkout "$DEFAULT_BRANCH"
   git pull --ff-only
   # Re-assert main is pristine before branching the staging base off it (a worker in
   # this wave may have leaked a checkout into main).
   "${CW_PY:-python3}" "$CW_HOME/scripts/git_safety.py" assert-main-pristine --main "$TARGET_REPO" --default-branch "$DEFAULT_BRANCH"
   git checkout -b "wave-$wave_number-staging"
   ```

2. **Merge each ticket branch** into the staging branch:
   ```bash
   git merge --no-ff "feat/$ticket_number-..." -m "feat: implement #$ticket_number — [title]"
   ```

3. **If merge conflicts occur** (expected when tickets in the same wave touch shared files):
   - Log which files conflict
   - Attempt automatic resolution for trivial conflicts (e.g., both sides added different imports)
   - For non-trivial conflicts: launch an **implementation worker** (contract: `docs/worker-contracts.md#implementation-worker`) to resolve the conflict, passing it both branches' changes and the epic contracts as constraints
   - After resolution, run the full test suite to verify the merge is clean

#### 4e: Wave integration check

Run the integration check **on the staging branch, before promoting to main**:

0. **Prove the gates bite before trusting them.** A gate only ever seen passing has not been shown to check anything (a stub `ratchet.json` once reported OK across 21 merged records while measuring nothing). Each self-test plants bad inputs in a throwaway copy and exits 1 if the gate lets one through:
   ```bash
   "${CW_PY:-python3}" "$CW_HOME/scripts/ratchet.py" self-test
   "${CW_PY:-python3}" "$CW_HOME/scripts/check_traceability.py" --self-test
   ```
   A failing self-test stops the wave: every later item in this list is unproven until it is fixed. A ratchet `check` that fails on `(no suites configured in ratchet.json)` is the empty pass-set failing closed. Declare the suite in `ratchet.json`; never accept the empty set.
1. **Full test suite**, captured as structured evidence (chief-wiggum#284) rather than bare prose — this is the run item 5 below reuses instead of paying for the suite twice:
   ```bash
   "${CW_PY:-python3}" "$CW_HOME/scripts/run_verification.py" --repo "$TARGET_REPO" --profile test,lint,build --json > "$CW_TMP/wave-$wave_number-verify.json"
   ```
   All steps must pass (`jq .ok "$CW_TMP/wave-$wave_number-verify.json"`).
2. **Linting**: covered by the `lint` profile above (or `golangci-lint run ./...` / `npx eslint` directly) — zero high-severity findings
3. **Build**: covered by the `build` profile above — verify the project compiles/builds cleanly
4. **Boot-and-hit** (chief-wiggum#352) — start the assembled service and probe **every route the epic declares**, not just a health endpoint. `go build ./...` and green package tests never compose the binary and ask it for a route: a duplicate `mux.Handle("/")` once panicked at startup and was found on deploy as a crash-loop, with `cmd/server` carrying no test files at all. Reaching a base URL is itself the startup check.
   ```bash
   # Boot however this target boots, then point $BASE_URL at it.
   "${CW_PY:-python3}" "$CW_HOME/scripts/check_boot_and_hit.py" "$EPIC_DIR" \
     --source "$TARGET_REPO" ${BASE_URL:+--base-url "$BASE_URL"} --format text
   ```
   Report-only. `not_served` (404/405) means a declared route was never wired; `unreachable` means the service did not answer at all. Mutating methods are NOT probed by default (firing POST/DELETE at a live service has side effects) and parameterized paths need `--path-param id=123` rather than a guessed value. **Without `--base-url` this is `inapplicable`, not a pass** — "if services can be started" is exactly the conditional that let the wiring bug through, so record the skip in the wave log instead of treating it as a clean smoke.
5. **Ratchet check** (if `$QUALITY_DIR/ratchet.json` exists; `docs/ratchet.md`) — the merged wave may not shrink the pass-set, weaken a contract, or rewrite a verifier test behind its green ID. Reuse item 1's junit report rather than re-running the suite (chief-wiggum#322); `--reuse-report` fails loudly when the report is missing or stale, which means a plain `score`, never a skip:
   ```bash
   REPORT=$("${CW_PY:-python3}" -c "import json; d=json.load(open('$CW_TMP/wave-$wave_number-verify.json')); print(next((s['report'] for s in d['steps'] if s['profile']=='test' and s.get('report')), ''))")
   SUITE=$("${CW_PY:-python3}" -c "import json; d=json.load(open('$QUALITY_DIR/ratchet.json')); js=[s['name'] for s in d['suites'] if s['parser']=='junit-xml']; print(js[0] if len(js)==1 else '')")
   if [ -n "$REPORT" ] && [ -n "$SUITE" ] && [ -f "$TARGET_REPO/$REPORT" ]; then
     "${CW_PY:-python3}" "$CW_HOME/scripts/ratchet.py" score --repo "$TARGET_REPO" --reuse-report "$SUITE=$TARGET_REPO/$REPORT"
   else
     "${CW_PY:-python3}" "$CW_HOME/scripts/ratchet.py" score --repo "$TARGET_REPO"
   fi
   "${CW_PY:-python3}" "$CW_HOME/scripts/ratchet.py" check --repo "$TARGET_REPO" --gate-verifier-tests
   ```
   `--gate-verifier-tests` only if `check_gate_validation.py ratchet --validation-dir "$CW_HOME/docs/quality/validation" --gate` passes (chief-wiggum#208); otherwise drop the flag and surface `weakened_verifier_tests` in the wave log. A violation blocks like a failing test: fix it on staging (or drop the offending ticket's merge) before promoting. Never edit the contract, verifier test, or journal to clear it — a deliberate revision is a journaled human act (`record --amend`/`--amend-verifier`); a genuinely flaky `missing_tests` case is `record --retire-case` with reason and expiry (#278), user-approved, never `--force`.
6. **Single-writer / traceability quick check** (report-only, wave-scoped) — if the epic has `docs/epics/<slug>/`, scope both checkers to what THIS wave changed with `--changed-since "$DEFAULT_BRANCH"` (see `docs/single-writer.md`, `docs/traceability.md`):
   ```bash
   "${CW_PY:-python3}" "$CW_HOME/scripts/check_single_writer.py" "$EPIC_DIR" --source "$TARGET_REPO" \
     --changed-since "$DEFAULT_BRANCH" --format text
   "${CW_PY:-python3}" "$CW_HOME/scripts/check_traceability.py" "$EPIC_DIR" --source "$TARGET_REPO" \
     --changed-since "$DEFAULT_BRANCH" --gate soundness --gate-scope changed --format text
   ```
   Single-writer is report-only: a fast wave-scoped signal, not the authoritative gate — `--changed-since` cannot see a stale writer outside this wave's diff. `/close-epic`'s coverage gate always scans the whole repo and is what actually blocks the epic.

   Traceability **soundness blocks**, scoped to this wave's diff (chief-wiggum#379): a `@cw-trace` direction error introduced by a worker is a hard blocker here, fixed on the staging branch before promoting, rather than being discovered an epic later. `--gate-scope changed` keeps epic-doc findings (malformed IDs, orphan BRs) report-only, since no worker may edit goalposts. Surface the remaining findings for the fixer; don't hard-block the wave on those.
7. **Prevention signals** (#216, report-only — NEVER blocking): `"${CW_PY:-python3}" "$CW_HOME/scripts/prevention_signals.py" --repo "$TARGET_REPO" --base "$DEFAULT_BRANCH"` over the merged staging diff — new duplication / dead code introduced / assertion-free tests added, appended to the wave report as reviewer information (same posture as `/implement` Step 7's 3b).

If the integration check fails:
- **Test failure caused by merge**: Fix it on the staging branch. Launch an implementation worker (contract: `docs/worker-contracts.md#implementation-worker`) to diagnose and fix.
- **Build failure**: This is a hard blocker. Fix before proceeding.
- Do NOT push until all checks pass.

#### 4f: Formal model conformance check (if formal models exist)

After the integration check passes but **before promoting to main**, run a conformance check against the formal models:

```bash
if [ "$HAS_FORMAL_MODELS" = true ]; then
  echo "=== Formal Model Conformance Check ==="

  # Check guard clause presence: for each REQUIRES in contracts.json,
  # grep the implementation for a corresponding guard/validation
  "${CW_PY:-python3}" "$CW_HOME/scripts/formal_models.py" validate "$MODELS_DIR/contracts.json"
  "${CW_PY:-python3}" "$CW_HOME/scripts/formal_models.py" validate "$MODELS_DIR/state-machines.json"

  # Verify invariants are covered by tests
  # For each invariant ID in the model, grep the test files
  for inv_id in $("${CW_PY:-python3}" -c "
import json
sm = json.load(open('$MODELS_DIR/state-machines.json'))
for inv in sm.get('invariants', []):
    print(inv['id'])
"); do
    if grep -r "$inv_id" "$TARGET_REPO/lib/__tests__/" >/dev/null 2>&1; then
      echo "  $inv_id: COVERED"
    else
      echo "  $inv_id: NOT COVERED in tests"
    fi
  done

  # Single-write-path / sanctioned-caller invariants: whatever THIS epic
  # actually declared (controls_field + sanctioned_writers), not a
  # hardcoded pattern from one target repo. code_query.py wraps
  # check_single_writer.py's writer inventory as a per-invariant query, so a
  # future epic's INV-<whatever> is covered without editing this skill.
  for inv_id in $("${CW_PY:-python3}" -c "
import json
sm = json.load(open('$MODELS_DIR/state-machines.json'))
for inv in sm.get('invariants', []):
    if inv.get('controls_field') and inv.get('sanctioned_writers'):
        print(inv['id'])
"); do
    result=$("${CW_PY:-python3}" "$CW_HOME/scripts/code_query.py" --repo "$TARGET_REPO" --epic "$EPIC_SLUG" --format json writers "$inv_id")
    violations=$(echo "$result" | jq '[.facts[] | select(.sanctioned == false)] | length')
    if [ "$violations" -gt 0 ]; then
      echo "  $inv_id: WARN — $violations unsanctioned writer(s)"
      echo "$result" | jq -r '.facts[] | select(.sanctioned == false) | "    " + .handle + " (" + (.symbol // "?") + ")"'
    else
      echo "  $inv_id: PASS — no unsanctioned writer found"
    fi
  done

  # Duplicated inline-auth detection (INV-auth-009-style "use the shared auth
  # helper" invariants). NOTE this is a DIFFERENT check from the writer
  # inventory above: inline auth checks are READS (a route re-deriving the
  # session/ownership answer itself), so check_single_writer/code_query's
  # writer scan cannot see them. Until an epic models its shared-helper rule
  # as a queryable invariant, keep the explicit grep — patterns come from the
  # epic's invariants.md ("shared helper" / "inline auth" rules), with the
  # original Next.js pair shown as the example default. Superseded only when
  # the epic's own invariant models this (e.g. a future read-path analog of
  # controls_field).
  inline_count=$(grep -r "getServerSession\|board\.userId ===" "$TARGET_REPO/app/api/" --include="*.ts" -l 2>/dev/null | wc -l | tr -d ' ')
  if [ "$inline_count" -gt 0 ]; then
    echo "  inline-auth: WARN — $inline_count route files still have inline auth checks"
    grep -r "getServerSession\|board\.userId ===" "$TARGET_REPO/app/api/" --include="*.ts" -l 2>/dev/null
  else
    echo "  inline-auth: PASS — no inline auth checks found"
  fi
fi
```

This is a signal, not a gate in the current implementation. Log the conformance results in the wave report. If coverage is below 80% on any category, flag it for the `/close-epic` retrospective. (`/close-epic`'s own `check_single_writer.py --gate coverage` is the authoritative, whole-repo blocker — this is a fast per-wave early warning, same relationship as the ticket-scoped `--changed-since` check in `/implement` Step 8.)

#### 4g: Promote staging to main

Only after the integration check passes, fast-forward the default branch to the staging branch:

```bash
git checkout "$DEFAULT_BRANCH"
git merge --ff-only "wave-$wave_number-staging"
git push origin "$DEFAULT_BRANCH"
git branch -d "wave-$wave_number-staging"
```

If the fast-forward fails (someone pushed to main in the meantime), rebase the staging branch and re-run the integration check.

**Remote CI is the floor, not the local check.** One product ran 11 days with `main` red on GitHub while ~35 tickets merged on a green local floor. After every push to `$DEFAULT_BRANCH`, wait for the Actions verdict on the pushed sha:
```bash
"${CW_PY:-python3}" "$CW_HOME/scripts/remote_ci.py" wait --repo "$owner_repo" \
  --sha "$(git rev-parse HEAD)" --branch "$DEFAULT_BRANCH"
```
`--sha` accepts 7–40 hexadecimal characters; short ids are resolved in the target
repository before the run lookup. Do not pipe the verdict through `tail`, `head`,
or another command: the pipeline can hide its nonzero exit status. Run it directly
and check its exit code.

- exit 0 (GREEN): go on.
- exit 1 (RED): **stop the line.** Do not start the next wave and do not merge anything else to `$DEFAULT_BRANCH` until a fix is pushed and `remote_ci.py` reports GREEN on it. Red that was already red before this wave is still red; fix it first.
- exit 2 (PENDING, including "no run appeared"): not green. Keep waiting or find out why CI did not run; do not stack a wave on top.
- exit 3 (NO_CI): the repo has no workflows. Say so in the wave report ("no remote CI — local floor only") rather than skipping silently.

Only proceed to the next wave after the push succeeds and remote CI is GREEN (or NO_CI is reported).

**Remove this wave's merged-ticket worktrees** (#329) — every ticket branch just merged into `$DEFAULT_BRANCH` above; its worktree has no more local work to do. `gc-worktrees` only removes a worktree whose branch is provably merged, so a PARKED ticket (protected-path violation, unresolved conflict — never merged this wave) survives without any separate bookkeeping; pass `--keep` for any ticket branch you know is parked as defense in depth:
```bash
"${CW_PY:-python3}" "$CW_HOME/scripts/git_safety.py" gc-worktrees --repo "$TARGET_REPO" --default-branch "$DEFAULT_BRANCH" \
  $(for b in "${PARKED_BRANCHES[@]:-}"; do echo "--keep $b"; done)
```

**Release the wave lock** acquired in 4d — every exit from the staging/promote phase (success, integration-check abort, or fast-forward failure requiring manual intervention) must release it, or the next wave (in this same run) blocks on itself:

```bash
"${CW_PY:-python3}" "$CW_HOME/scripts/wave_lock.py" release --repo "$TARGET_REPO" --session "$SESSION_ID"
```

#### 4h: Update traceability

After the wave merges, update the traceability matrix for all tickets in the wave:
- Mark acceptance criteria as `covered` where tests were written
- Note any gaps for the `/close-epic` retrospective

**Journal the ratchet** (if `$QUALITY_DIR/ratchet.json` exists — `$QUALITY_DIR` already resolved at Step 1, #324): record the merged wave so its passing tests advance the high-water mark, and give the next session amnesia context:

```bash
"${CW_PY:-python3}" "$CW_HOME/scripts/ratchet.py" record --repo "$TARGET_REPO" \
  --event wave --ref "wave-$wave_number" --merged \
  --notes "<tickets merged, anything parked and why>"
```

Commit the traceability and ratchet updates to main (embedded mode only — in sidecar mode the journal/state live outside the target, so there is nothing to commit in-tree).

### Step 5: Create PRs (optional)

By the time all waves complete, all code is already on main (merged directly). However, if the user prefers PRs for audit trail:

For each ticket implemented, create a **retroactive PR** (already merged) by commenting on the issue with:
- Summary of changes
- Test evidence
- Review findings
- Link to the merge commit

Alternatively, create a single **epic-level PR** from a branch that contains all the wave commits, for a consolidated review.

Ask the user which approach they prefer, or if direct-to-main is fine.

### Step 6: Final report

```markdown
## Wave Implementation Complete: [Epic Name]

### Waves executed: N
| Wave | Tickets | Status | Duration |
|------|---------|--------|----------|
| 1 | #42, #45 | merged | ~25 min |
| 2 | #43, #46 | merged | ~35 min |
| 3 | #44 | merged | ~20 min |

### Per-ticket summary
| Ticket | Branch | Tests | Review | Design fidelity | Merge | Issues |
|--------|--------|-------|--------|-----------------|-------|--------|
| #42 | feat/42-... | 12 pass | 2 fixes applied | n/a (backend) | clean | — |
| #43 | feat/43-... | 8 pass | 1 fix applied | n/a (backend) | clean | — |
| #44 | feat/44-... | 15 pass | 3 fixes applied | ✓ screenshots reviewed, tokens bound | conflict resolved | OrderList merge |

For frontend tickets, link the screenshot directories so the human can see what shipped.

### Merge conflicts resolved: N
- [Details of each conflict and how it was resolved]

### Remote CI on the default branch
[GREEN on <sha> | RED — line stopped at <sha> | NO_CI — no workflows, local floor only]

### Integration check results
- All waves passed integration checks
- Pre-existing failures fixed: N

### Next steps
1. `/close-epic owner/repo --epic "Epic: [Name]"` — run integration tests, mutation testing, and full epic validation
```

### Step 7: Offer next steps

After all waves complete:
1. If all tickets in the epic are now closed: suggest `/close-epic`
2. If some tickets remain open: list them and ask if they should be implemented in another wave
3. Close implemented issues:
   ```bash
   "${CW_PY:-python3}" "$CW_HOME/scripts/tracker.py" --repo-root "$TARGET_REPO" complete "$owner_repo#$ticket_number" \
     --summary "Implemented in wave $wave_number. Merged to $DEFAULT_BRANCH." --holder "wave-$wave_number"
   ```

## Key Principles

- **Waves respect the dependency graph.** A ticket never starts until all its dependencies have merged to main. This is a hard constraint, not an optimisation hint.
- **Each worker runs the full /implement loop.** No shortcuts — TDD, multi-AI review, linting, tests. The parallelism is in running multiple tickets simultaneously, not in cutting steps per ticket.
- **The orchestrator owns the merge.** Workers produce branches. The orchestrator merges, resolves conflicts, and runs integration checks. Workers never merge or create PRs.
- **Integration checks between waves catch seam bugs early.** A test that passes in isolation but fails after merge is exactly the kind of bug this workflow is designed to catch.
- **Max-parallel limits API pressure.** Two concurrent tickets means up to 8 simultaneous AI API calls (3-4 consultations per ticket). Respect rate limits. Increase only with high-tier API access.
- **Failed tickets don't block the wave.** If one ticket in a wave fails, the other tickets in that wave can still merge. The failed ticket is retried or deferred to a later wave.
- **Pre-flight catches auth failures early.** Discovering expired Codex auth 20 minutes into a 3-ticket wave wastes all 3 tickets' work. Check before launching.
- **Unknowns gate work; they don't ride along.** A `TBD:` in an artifact means "we don't actually know this yet". Implementing a dependent ticket anyway converts the unknown into silent wrong code. Resolve it or defer the ticket — those are the only two options.
