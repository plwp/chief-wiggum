# Plan Epic - Dependency-Ordered Epic Planning

Group related issues into a coherent epic with a dependency graph, integration risks, and ticket ordering. An epic is a coherent unit of user value, not an arbitrary time-box.

## Usage
```
/plan-epic <owner/repo> [epic description or issue numbers]
/plan-epic <owner/repo> --from-debt [--budget-count N] [--budget-severity-floor S] [--budget-cluster-cap N]
```

## Parameters
- `owner/repo`: GitHub repository in `owner/repo` format
- Optional: free-text epic description ("multi-tenant auth") or explicit issue numbers ("#12 #15 #18")
- `--from-debt`: plan a **remediation epic** from the debt inventory instead of the backlog (see below); requires at least one budget flag

## `--from-debt` mode: remediation epic from the debt inventory

Turns `debt.json` (chief-wiggum#214, produced by `scripts/debt_inventory.py`
or `/adopt`) into a budgeted, dependency-ordered remediation epic. The
mechanics are in the tested script — the workflow's job is to run it and then
feed its ticket plan through the NORMAL epic flow below. See
`docs/remediation.md` for the full doctrine.

### Step F1: Run the planner (budget is REQUIRED)

```bash
"${CW_PY:-python3}" "$CW_HOME/scripts/plan_from_debt.py" plan "$owner_repo" \
  --budget-count 5            # and/or --budget-severity-floor medium and/or --budget-cluster-cap 8
```

It refuses (exit 2) without at least one budget flag — an unbudgeted
remediation epic is unbounded scope. Counts/caps must be >= 1, and
`--budget-severity-floor low` alone is refused too ('low' excludes nothing —
combine it with a count/cap). It writes `remediation-plan.json` +
`remediation-plan.md` to the resolver quality dir (`--debt PATH` / `--out DIR`
to override). Clustering is mechanical with documented precedence: (a) one
ticket per clone class, (b) module/directory, (c) change-coupling merge —
recorded in the plan's `clustering.precedence`. Each ticket's derived pathset
sanctions only IN-SCOPE files; out-of-scope locations of partially-in-scope
items ride separately as `boundary_locations` (informational, never
sanctioned), and the plan records `baseline_ids` for `verify`'s
moved-not-resolved check.

### Step F2: File boundary referrals (report, never auto-fix)

For each entry in the plan's `boundary_referrals` (items whose every location
is outside the #213 domain scope, plus the engine-captured entries from
`debt.json`'s `boundary` section — e.g. clone classes dropped for
out-of-scope members), create an issue **for the owning team** using the
pre-filled `issue_title`/`issue_body` (rendered from
`templates/boundary-finding.md`). These findings are NEVER ticketed into the
remediation epic and never fixed from our side.

### Step F3: Create the epic tickets

For each entry in the plan's `tickets` (dependency-ordered), create an issue
via the tracker with:
- the plan's `title`, labeled **`refactor`** (this drives `/implement`'s
  refactor ticket-kind — characterization tests before any code change)
- a body carrying the ticket's **`DEBT-` ids**, `locations`, severity rollup,
  and derived `pathset` verbatim (traceability for debt: fix commits reference
  the ids, and `/close-epic` re-runs the inventory to prove they're gone)
- grandfathered ids marked as such (remediating them before expiry is the
  point — chief-wiggum#215)

Then continue with the normal flow: Step 3's dependency graph comes straight
from each ticket's `depends_on`, Step 5's "Not in This Epic" section lists the
plan's `excluded` items with their reasons (`over_budget` /
`below_severity_floor` / `over_cluster_cap`) — **leftover inventory is the
normal end state, not a failure** — and Step 6 records the epic as usual.
`/close-epic`'s remediation-acceptance step (`plan_from_debt.py verify`) is
this epic's acceptance test.

## Workflow

### Step 0: Resolve CW_HOME, the target repo root, and the tracker backend

```bash
CW_HOME="${CHIEF_WIGGUM_HOME:-$HOME/repos/chief-wiggum}"
CW_HOME=$(python3 "$CW_HOME/scripts/env.py" home)
# Pin the interpreter CW scripts run under. A bare `python3` is whatever
# the shell resolves, so a Homebrew bump silently strands keyring /
# jsonschema / google-genai and kills consults mid-phase (chief-wiggum#374).
CW_PY=$(python3 "$CW_HOME/scripts/env.py" python) || CW_PY=python3
target_root=$("${CW_PY:-python3}" "$CW_HOME/scripts/repo.py" resolve "$owner_repo")
backend=$("${CW_PY:-python3}" "$CW_HOME/scripts/tracker.py" --repo-root "$target_root" backend)
```

`$target_root` is the local checkout of the target repo; every `tracker.py`
call below passes `--repo-root "$target_root"` so the target repo's
`docs/cw/tracker.json` backend config is honored regardless of the current
working directory. `$backend` (`github`, `local`, ...) gates the
GitHub-specific milestone plumbing below — when the repo is configured
`local`, this workflow must never mutate GitHub.

**Direction gate.** A product-wide stop verdict or open direction question blocks planning any epic (see `/implement-wave` Step 1 for what the gate is and why only the operator can clear it):
```bash
"${CW_PY:-python3}" "$CW_HOME/scripts/direction_gate.py" check --repo "$target_root" --action plan-epic
```
On exit 1, STOP: relay each blocked item and its `rule` command to the operator and end the turn. A generic "go ahead" is not a ruling.

### Step 1: Load the backlog

Resolve the backlog via `tracker.py` instead of calling `gh issue` directly —
this is what makes the workflow backend-agnostic. See `docs/tracker.md` for
the full interface.

```bash
"${CW_PY:-python3}" "$CW_HOME/scripts/tracker.py" --repo-root "$target_root" list "$owner_repo"
```

This returns every issue (any state) with full metadata (`ref`, `title`,
`body`, `state`, `labels`, `assignee`, `epic`, `url_or_path`). Derive the
open/closed/assigned views you need from this single JSON list client-side
(filter on `state`/`assignee`) rather than issuing separate queries. Keep the
`ref` values — they are what Step 6 groups (`gh:owner/repo#N` for the
`github` backend, `local:docs/issues/NNNN.md` for `local`).

For the `github` backend only, also fetch milestones to see if there's
existing epic-level organisation (milestones are GitHub-specific metadata,
not part of the tracker-agnostic `Issue` shape). For other backends the
`epic` field on each issue already carries the grouping.
```bash
if [ "$backend" = "github" ]; then
  gh api repos/$owner_repo/milestones --jq '.[] | {title, description, open_issues, closed_issues}'
fi
```

### Step 2: Identify the epic

If the user provided issue numbers, fetch those specific issues and infer the epic theme.

If the user provided a description (e.g., "order flow" or "auth overhaul"), scan the backlog and group issues that belong to this theme. Use title, labels, description, and cross-references to cluster.

If neither was provided, present the backlog grouped by natural themes and ask the user which cluster to plan as an epic.

Present the candidate epic:
- **Epic name**: A short, descriptive name (e.g., "Order Lifecycle", "Multi-Tenant Auth")
- **Goal**: One sentence — what user value does this epic deliver when complete?
- **Candidate tickets**: List with number, title, type, effort estimate

Ask the user to confirm or adjust the ticket set.

Once the epic is named, check the gate for that epic too. A stop on an epic blocks re-planning it, and blocks filing new tickets into it, until the operator rules:
```bash
EPIC_SLUG=$("${CW_PY:-python3}" "$CW_HOME/scripts/env.py" slug "Epic: [Name]")
"${CW_PY:-python3}" "$CW_HOME/scripts/direction_gate.py" check --repo "$target_root" --epic "$EPIC_SLUG" --action plan-epic
```

### Step 2a: Write the per-epic assumption ledger

Read `$CW_HOME/docs/assumptions.md` and initialize this epic's ledger:

```bash
"${CW_PY:-python3}" "$CW_HOME/scripts/assumptions.py" init --repo "$target_root" --epic "$EPIC_SLUG"
```

Read the printed `assumptions.json` path and preserve earlier entries. Add each
planning guess in plain words with agent/date, used_in, data_test,
settling_question and class: agent. Check proposed rules against customer words
and available target data; cite the source or ASM wherever a rule/limit/default
is used. Mark ASM-backed facts **UNVERIFIED** in the plan and ticket briefs.
Assumptions never block work or become dependencies. A contradicting customer
or human decision supersedes the ASM immediately; record it and update all
uses under the shared contract. Persist the ledger with the epic artifacts
(commit embedded files; retain resolved sidecar files outside the target).

### Step 3: Build the dependency graph

For each ticket in the epic, determine:
1. **Hard dependencies**: "X must land before Y" (data model before API, API before UI)
2. **Soft dependencies**: "X is easier after Y but could be done in either order"
3. **Integration points**: Where will two or more tickets modify the same file, API, data model, or screen?

Present as an ordered implementation sequence:

```markdown
## Epic: [Name]

### Implementation Order
1. #42 - Define order data model (S) — foundation, blocks everything
2. #43 - Order API endpoints (M) — depends on #42
3. #44 - Order admin UI (M) — depends on #43, shares screen with #46
   ⚠️ Integration risk: #44 and #46 both modify OrderList component
4. #45 - Order notifications (S) — depends on #43
5. #46 - Order customer portal (L) — depends on #43
   ⚠️ Integration risk: #44 and #46 both read order status differently

### Dependency Graph
[mermaid diagram showing the dependency DAG]

### Integration Risks
- OrderList component: touched by #44 and #46 — define shared contract in /architect
- Order status field: read by #44, #45, #46 with different assumptions — need single source of truth
- Notification trigger: #45 hooks into #43's create endpoint — coordinate API contract
```

### Step 4: Identify cross-cutting concerns

These are things that span multiple tickets and MUST be resolved before implementation begins (in `/architect`):

- **Shared data models**: What entities do multiple tickets read/write?
- **API contracts**: What endpoints do multiple tickets depend on?
- **State machines**: What states/transitions span tickets?
- **Shared UI components**: What screens or components do multiple tickets touch?
- **Invariants**: What rules must hold across the full epic? (e.g., "an order always has a customer_id after confirmation")

Present these explicitly — they become the input to `/architect`.

### Step 5: Confirm the plan

Present the full epic plan:

```markdown
## Epic Plan: [Name]

### Goal
[One sentence]

### Tickets (in implementation order)
[Ordered list with dependencies noted]

### Cross-Cutting Concerns (for /architect)
- [List of shared models, contracts, state machines, invariants]

### Integration Risks
- [Where tickets overlap — these get integration tests in /architect]

### Estimated Total Effort
- Small: X, Medium: Y, Large: Z

### Not in This Epic
- [Tickets deliberately excluded, with reason]
```

Ask the user to confirm. Adjust if needed.

### Step 6: Record the epic (grouping + dependency graph)

The epic needs two durable artifacts: the **grouping** (which issues belong to
it) and the **dependency graph** (a machine-readable block `/implement-wave`
parses to compute waves, without brittle markdown parsing).

First generate the `<!-- DEPENDENCIES -->` block from a JSON adjacency map
with the tested formatter (it de-dupes and sorts deps so the output always
matches the parser). This is backend-independent:

```bash
DEPS=$("${CW_PY:-python3}" "$CW_HOME/scripts/epic_metadata.py" format-deps '{"42": [], "43": [42], "44": [43], "45": [43], "46": [42]}')
```

The block is an HTML comment (invisible in rendered markdown) with one line per ticket in the format `#N: [#dep1, #dep2]`; empty brackets `[]` means no dependencies. This block is the **canonical source** for the dependency graph. Do not hand-write it; always generate it with `format-deps` so it round-trips through the parser.

**Where the block is stored depends on the backend.** For `github` it lives in
a milestone description (as today); for any other backend it lives in
`docs/epics/<slug>/epic.md` in the target repo, committed to git, so
`/implement-wave` has a storage path with no GitHub dependency. Never run the
`gh api` milestone mutation when the repo is configured with a non-github
backend:

```bash
if [ "$backend" = "github" ]; then
  gh api repos/$owner_repo/milestones -f title="Epic: [Name]" -f description="$(cat <<EOF
[Goal]

$DEPS
EOF
)"
else
  EPIC_SLUG=$("${CW_PY:-python3}" "$CW_HOME/scripts/env.py" slug "Epic: [Name]")
  mkdir -p "$target_root/docs/epics/$EPIC_SLUG"
  cat > "$target_root/docs/epics/$EPIC_SLUG/epic.md" <<EOF
# Epic: [Name]

[Goal]

$DEPS
EOF
  git -C "$target_root" add "docs/epics/$EPIC_SLUG/epic.md"
  git -C "$target_root" commit -m "docs: record epic plan for Epic: [Name]"
fi
```

Then assign all epic tickets to the epic via `tracker.py group`, using the
`ref` values captured in Step 1 (`gh:owner/repo#N` refs for `github` — the
milestone above already exists, so this only assigns issues to it;
`local:docs/issues/NNNN.md` refs for `local`, where grouping is a frontmatter
`epic` field):

```bash
"${CW_PY:-python3}" "$CW_HOME/scripts/tracker.py" --repo-root "$target_root" group "Epic: [Name]" "$ref1" "$ref2" "$ref3"
```

### Step 7: Offer next steps

First perform the full-prose LLM review in `docs/assumptions.md` against the
resolved epic directory. Read every exported file, write the claim spans
yourself, then run traceability with
`--assumption-review "$ASSUMPTION_REVIEW_TMP/review.json"`. Include findings and
any unexercised review in the hand-back; assumptions remain report-only.

```markdown
Epic planned. Next steps:
1. `/architect owner/repo --epic "Epic: [Name]"` — define contracts, invariants, and integration tests before implementation
2. Then `/implement owner/repo#42` for the first ticket (it will pick up the epic context)
3. Or `/implement-wave owner/repo --epic "Epic: [Name]"` to implement all tickets in parallel waves
```

## Key Principles

- **Epics are goal-shaped, not time-shaped.** "Order flow works end-to-end" is an epic. "Two weeks of work" is not.
- **Order by dependencies, not priority.** A P2 data model ticket that blocks three P1 UI tickets goes first.
- **Name the integration risks explicitly.** Every pair of tickets that touches the same surface area gets flagged. These become integration tests in `/architect`.
- **Cross-cutting concerns are the input to /architect.** Don't try to resolve them here — just identify them clearly.
