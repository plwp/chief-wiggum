# Seed - Architecture Brainstorm & Issue Seeding

Interactive brainstorming session that explores a project's requirements, establishes architecture decisions with multi-AI consultation, and seeds the backlog with well-structured GitHub issues.

## Usage
```
/seed <owner/repo>
```

## Parameters
- `owner/repo`: Target GitHub repository

## Workflow

### Step 0: Resolve paths and session temp

```bash
CW_HOME="${CHIEF_WIGGUM_HOME:-$HOME/repos/chief-wiggum}"
CW_HOME=$(python3 "$CW_HOME/scripts/env.py" home)
# Pin the interpreter CW scripts run under. A bare `python3` is whatever
# the shell resolves, so a Homebrew bump silently strands keyring /
# jsonschema / google-genai and kills consults mid-phase (chief-wiggum#374).
CW_PY=$(python3 "$CW_HOME/scripts/env.py" python) || CW_PY=python3
CW_TMP=$("${CW_PY:-python3}" "$CW_HOME/scripts/env.py" tmp)
```

Resolve the target repo:
```bash
TARGET_DIR=$("${CW_PY:-python3}" "$CW_HOME/scripts/repo.py" resolve "$owner_repo")
```

### Step 1: Understand the project

Read all available project documentation in the target repo:
- README, CLAUDE.md, REQUIREMENTS.md, or similar planning docs
- Any existing architecture docs, brainstorming notes, transcripts
- Existing code structure (if any)

If the repo is empty or has no requirements docs, tell the user and suggest they run `/transcribe` first to capture a discovery session.

**Summarise** what you've found: what the project is, what's been decided, what's still open.

### Step 2: Explore sister projects (if any)

Ask the user: "Are there any existing repos I should explore for patterns, tech stack, or lessons learned?"

If yes, send a background **explorer worker** (contract: `docs/worker-contracts.md#read-only-explorer-worker`) to analyse the sister repo; it signals completion by writing its findings artifact. *Claude Code adapter:* `subagent_type: "Explore"`, thoroughness "very thorough", in the background. The worker should report on:
- Tech stack and architecture patterns
- What works well (patterns worth replicating)
- What's painful (patterns to avoid)
- Database, auth, deployment, testing patterns
- AI/LLM integration (if any)

Continue the conversation while the agent works.

### Step 2.5: Ingest domain ground truth

Most seed failures are not bad architecture — they're architecture built on **guessed facts**. Before brainstorming, find out what real sources of truth exist and ingest them. Ask the user:

1. **Existing data model** — "Does this product read from or write to an existing data source? Where does its truth live?" If yes, ingest it **before any data contracts are written**:
   - The semantic/modeling layer (dbt, Dataform, LookML, a metrics store) — canonical metric definitions, dimensions, measures
   - The physical schema — introspect it (run `\d`/`SHOW CREATE TABLE`/`db.collection.findOne()` against a real instance, or read migration files). Never trust table/column names from memory or docs alone.
   - The transformation repo's **history and PRs** — deprecations, frozen sources, unit/locale normalisation rules, test-record exclusions, dedup patterns, known-bad data. Send an **explorer worker** (contract: `docs/worker-contracts.md#read-only-explorer-worker`) over the repo history; caveats live in PR descriptions, not schemas.
2. **Real use cases** — "Where do real user requests live?" (issue tracker, support queue, team chat channels, existing dashboards). If accessible, mine them with a worker to derive:
   - The question patterns the product must answer (these become golden eval cases for `/architect` traceability)
   - The dimensions/measures/entities users actually slice by
   - Domain caveats stated by the team ("ignore test accounts", "EU revenue is net of VAT")
   - Demo scenarios and UI suggestion prompts/empty-state copy grounded in real requests

Write the findings to `$CW_TMP/domain-context.md` with **citations** (file paths, PR links, ticket links) for every claim. Agent guesses go into the per-epic ledger below and remain **UNVERIFIED**; they never become `TBD:`/`UNRESOLVED:` blockers. Keep genuinely unresolved external-interface requirements in the existing provenance workflow.

If the product has no existing data source and no usage history (true greenfield), note that in `domain-context.md` and move on — don't invent ceremony.

**If the product holds regulated or sensitive data** (health, financial, biometric, children's, government-classified, or PII at scale), also research and fill `templates/compliance-requirements.md` into `$CW_TMP/compliance-requirements.md` (copied to `docs/compliance-requirements.md` at Step 7). This is where the compliance posture is grounded before contracts are written — data classification, privacy/cross-border law, retention + legal hold, de-identification, and the **AI/LLM data-path gate** (if regulated data is sent to any third-party model, its residency / no-training / no-retention posture is a GO/NO-GO gate resolved *here*, not deferred — it frequently overturns the default cloud/provider choice). Unconfirmed obligations get `TBD:` markers and gate dependent tickets; `/saas-gate` later verifies the filled doc. This is heavy web/legal research — spin it out to parallel workers by dimension (privacy law, security frameworks, data-path, retention) and keep only the cited findings.

**EU AI Act territorial scope — a SEPARATE trigger from the data-sensitivity check above (chief-wiggum#316).** The Act does not key on regulated data; it keys on AI functionality and where the output lands. Ask independently of the data question: "does this product have any AI functionality (chat/assistant, recommendation, scoring, generative content, emotion/biometric inference), and could its output or users be in the EU?" Record the answer as an explicit value — never a silent absence — for `/architect` to carry into `docs/compliance/ai-act.json`:

- `eu_scope: in_scope` — AI functionality exists AND a plausible EU nexus (Art. 2(1)(a) market placement, or Art. 2(1)(c) output used in the Union), with the reason and Art. 2 limb relied on.
- `eu_scope: out_of_scope` — no AI functionality at all, OR no plausible EU nexus, with the reason.
- `eu_scope: TBD` — genuinely unclear (e.g. an AI feature is planned but the target market isn't decided yet). `TBD:` gates dependent tickets via `check_unresolved.py`, same as any other unconfirmed fact.

Write this to `$CW_TMP/eu-scope.md` (one paragraph: value, reason, limb) — `/architect` reads it when producing `docs/compliance/ai-act.json`.

### Step 2.6: Reality probe (before any architecture)

One product CW built ran 18 days before anyone checked its target against real data. When someone finally did, a 22-pair hand check found what the product was built to find, and a grep found as much as the product did. Do that hand check now, before the brainstorm, while it is cheap.

Fill `$CW_HOME/templates/reality-probe.md` into `$CW_TMP/reality-probe.md`: the operator's success question in their words; a hand check against **real** data (a production or production-like source you actually opened, never a fixture), answering the question as well as it can be answered today; and the baseline, meaning what the simplest script or manual check finds. Then:
```bash
"${CW_PY:-python3}" "$CW_HOME/scripts/direction_gate.py" probe-check "$CW_TMP/reality-probe.md"
```
Do not start Step 3 until it exits 0. Passing only proves the sections are filled in and a real source is cited; a presence check is not evidence. Show the operator the hand-check answer and the baseline result. If the baseline already answers the success question, say so plainly: the product has to beat it or should not be built. If the operator decides to stop or narrow, record it with `direction_gate.py stop --product` (see `/implement-wave` Step 1).

### Step 3: Interactive architecture brainstorm

Work through the key architecture decisions with the user. Don't assume — ask. Cover:

1. **Backend language/framework** — Consider: what will the AI writing the code produce best? What ecosystem fits the problem domain?
2. **Frontend stack** — If the user has a preference, use it. If not, recommend modern defaults.
3. **Design source & brand** — the most important UI question, asked FIRST, not as an afterthought:
   - "Is there an existing design system, component library, or brand we must match?"
   - "Is this replicating or extending an existing product? If so, where does its UI live?"
   - If yes to either, **ingest the design source as a first-class input**:
     - Extract design tokens (palette including brand gradients, typography scale, spacing, radii) from the existing CSS/theme files or brand kit
     - Prefer **adopting** the existing component library over hand-rolling
     - Capture reference screenshots/URLs of the product to match; for replication projects, clone or link the existing UI source as a styling reference
   - If genuinely net-new, don't design it in this conversation — record audience, tone preferences, and any constraints, and route the actual design work to `/design` (divergent rendered mockups → human choice → extracted tokens). "Default component-library theme" is not a decision — it's how brandless admin-tool UIs ship (see the shipped multi-provider video SaaS retro on this).
   - Record the design source in the architecture decisions — `/design` turns it into `docs/design/` (binding tokens, approved mockups, reference screenshots), `/architect` folds that into the `design` section of `ui-spec.json`, and the design-fidelity gate in `/implement` reviews rendered screenshots against it.
4. **Database** — Schema flexibility vs relational integrity. Audit trail requirements. Multi-tenancy model.
5. **AI/LLM integration** — Which model provider? RAG vs context stuffing? Structured output? Streaming?
6. **Infrastructure & deployment** — Cloud provider, cost optimisation, IaC.
7. **Authentication & authorisation** — Who are the users? What roles? Any anonymous flows?
8. **Streaming & real-time** — SSE, WebSockets, or polling? What needs to be real-time?
9. **Document/file generation** — Any server-side rendering? What formats?
10. **Mobile vs desktop** — What's the primary device?
11. **Multi-tenancy** — Needed from day one? What model?

Incorporate findings from the sister project exploration (Step 2) as they arrive.

Don't try to cover everything in one pass. Let the conversation flow naturally. The user may have strong opinions on some topics and none on others.

### Step 4: Capture architecture decisions

Once the key decisions are made, write them to `$CW_TMP/architecture-decisions.md`:
- What we're building (one paragraph)
- Each decision with rationale
- Patterns carried forward from sister projects
- Lessons learned to apply
- Open questions (deferred) — anything that must be confirmed against an external source gets a `TBD:` marker so downstream gates catch it

Show the user a summary and confirm the decisions look right before proceeding.

### Step 4.5: Select applicable registry patterns

Registry patterns are proven, opinionated architecture + process shapes CW can stamp into the product (see `docs/patterns-registry.md`). Selecting them here means `/architect` folds their invariant clusters into epic contracts by stable id instead of re-deriving them — the connected requirements and their gates arrive as a set.

Load the selectable catalog:

```bash
"${CW_PY:-python3}" "$CW_HOME/scripts/apply_pattern.py" --catalog --format json
```

Each entry has an `id`, `category`, and `applies_when` (the selection criteria). **Reason over `applies_when` against this product's shape** and propose the patterns that fit — think in groups: the **saas-infra floor** (`multi-tenant-isolation` for any multi-tenant product; `provider-neutral-adapter` for any swappable external vendor), the **monetization surface** you're actually charging for (`tiered-subscription`, `frictionless-onboarding`), and always the **monitoring group** underneath (`engagement-instrumentation`) so the rest are measurable. Note `depends_on` — selecting a pattern pulls its floor.

**This is a "chosen, not converged" human checkpoint** — like `/design`. Present the proposed set with one-line rationale each, and get the user's confirmation. Two bindings are the user's call, not a default:
- **Which patterns** actually apply (don't over-stamp — a pattern is real attack surface + maintenance).
- **The per-app trust bindings.** For every pattern with signal sources (`improvement-loop`, `engagement-instrumentation`), bind each source `trusted` (internal/authenticated) or `untrusted` (end-user-supplied). A public app's user-feedback source is `untrusted` and auto-gets the quarantine gate; an internal tool binds everything `trusted`. Same pattern, trust-appropriate behavior.

For each confirmed pattern, install its contract pack into the target repo (binding what you can from the architecture decisions; leave required params you can't confirm as `TBD:`):

```bash
"${CW_PY:-python3}" "$CW_HOME/scripts/apply_pattern.py" <id> --target-dir "$TARGET_REPO" \
  --param <k>=<v> ...   # e.g. --param billing_provider=stripe --param tenant_key=provider_id
```

Record the chosen set + trust bindings in `$CW_TMP/architecture-decisions.md` (they're part of the product's design record). The written `docs/patterns/` artifacts are committed with the architecture at Step 7; `/architect` reads them via `--list-adopted`. If no pattern fits (rare for a SaaS), say so and move on — don't force it.

### Step 5: Multi-AI consultation

Write a consultation prompt to `$CW_TMP/consultation-prompt.md` asking for a critical review of the architecture decisions. The prompt should ask:
1. What's solid?
2. What concerns you?
3. What's missing?
4. Specific technical feedback on the key decisions
5. Cost optimisation traps

Fire the `explorer` quorum (providers run in parallel, with retries + output validation) using `consult_ai.py`:
```bash
"${CW_PY:-python3}" "$CW_HOME/scripts/consult_ai.py" --role explorer "$CW_TMP/consultation-prompt.md" \
  --context "$CW_TMP/architecture-decisions.md" --output-dir "$CW_TMP/consult"
```

Responses land at `$CW_TMP/consult/explorer-<provider>.md` with status in `explorer-manifest.json`. Continue the conversation or work on other steps while waiting.

### Step 6: Synthesise AI feedback

When both reviews are back:
1. Read both reviews
2. Present a **synthesis** to the user: what both agree on, unique insights from each, top 3 recommended changes
3. Fold accepted changes into the architecture decisions document
4. Update `$CW_TMP/architecture-decisions.md` with the revised decisions

### Step 7: Commit architecture decisions

Copy the finalised architecture decisions to the target repo as `ARCHITECTURE.md`. If Step 2.5 produced domain context, copy it to `docs/domain-context.md` — `/architect` loads it before writing data contracts. If Step 2.5 produced a compliance-requirements doc (regulated-data products), copy it to `docs/compliance-requirements.md` — `/architect` folds it into security/privacy contracts and `/saas-gate` verifies it. `$CW_TMP/eu-scope.md` (the EU AI Act territorial-scope determination, chief-wiggum#316) always exists once Step 2.5 ran, regardless of the data-sensitivity trigger — copy it to `docs/eu-scope.md`; `/architect` reads it when producing `docs/compliance/ai-act.json`. Update `CLAUDE.md` if the tech stack has changed from what was previously documented.

If Step 4.5 selected patterns, the installer already wrote `docs/patterns/` (adoption record + contract packs) and registered protected paths in `docs/quality/ratchet.json` — commit those too.

Commit and push:
```bash
cd "$TARGET_DIR"
mkdir -p docs
cp "$CW_TMP/domain-context.md" docs/domain-context.md 2>/dev/null || true
cp "$CW_TMP/compliance-requirements.md" docs/compliance-requirements.md 2>/dev/null || true
cp "$CW_TMP/eu-scope.md" docs/eu-scope.md 2>/dev/null || true
cp "$CW_TMP/reality-probe.md" docs/reality-probe.md
git add ARCHITECTURE.md CLAUDE.md docs/reality-probe.md docs/domain-context.md docs/compliance-requirements.md docs/eu-scope.md docs/patterns docs/quality/ratchet.json
git commit -m "Add architecture decisions from seed session"
git push
```

### Step 8: Seed the backlog

A product-wide stop verdict or open direction question blocks seeding tickets. Run the gate first and stop on exit 1 (see `/implement-wave` Step 1):
```bash
"${CW_PY:-python3}" "$CW_HOME/scripts/direction_gate.py" check --repo "$TARGET_DIR" --action file-ticket
```

Based on the architecture decisions, domain context, and requirements docs, plan out the initial issues. Where Step 2.5 mined real use cases, fold them in: derived question patterns become acceptance criteria and golden eval cases, and team-stated caveats become explicit constraints on the relevant issues. Organise by:
- **Foundation** — Repo scaffold, infrastructure, database, auth, audit trail
- **Core engine** — AI pipeline, knowledge base, streaming
- **Milestone 1** — First user-facing value (often a free tier or demo)
- **Milestone 2** — Core paid features
- **Milestone 3** — Advanced features, ongoing workflows

**Assumption ledger before authoring the backlog (#497).** Read `$CW_HOME/docs/assumptions.md`.
For each epic/milestone above, choose its actual name as `$EPIC_NAME` and run:

```bash
"${CW_PY:-python3}" "$CW_HOME/scripts/assumptions.py" init --repo "$TARGET_DIR" --epic "$EPIC_NAME"
```

Write all guesses from discovery and architecture into that epic's resolved
`assumptions.json` (plain words, agent/date, used_in, data_test, settling_question,
class: agent). Include shared product guesses in each epic where used, preserving
their original identity/date and cross-referencing their source. Compare proposed
limits with target data before adopting them. Follow the shared contract for
non-blocking work and immediate supersession by customer/human decisions;
carry ASM references and **UNVERIFIED** labels into issue briefs. Persist each
ledger alongside the epic artifacts, including in sidecar mode.

After authoring each epic's prose and backlog, perform the full-prose LLM
review in `docs/assumptions.md` against that epic's resolved directory. Read
every exported file, write the claim spans yourself, then run traceability with
`--assumption-review "$ASSUMPTION_REVIEW_TMP/review.json"`. Include findings and
any unexercised review in the hand-back; assumptions remain report-only.

For each issue, define:
- Clear title (imperative voice)
- Description with context
- Acceptance criteria (checkboxes)
- Labels (create labels first if they don't exist)

**Always include these repo-specific foundation items:**
- **Copy `pre-merge-check.sh`** — Copy `$CW_HOME/templates/pre-merge-check.sh` to `scripts/pre-merge-check.sh` in the target repo. This language-agnostic script auto-detects project layers (Go, Node, Python, Rust) and runs their test/lint/build commands. It serves as the CI gate for repos without branch protection. Reference it in the target repo's CLAUDE.md.
- **Create /test skill** — A `.claude/commands/test.md` skill for the target repo that runs the full test suite (backend + frontend + E2E), reports results, and optionally fixes failures. Should detect the project's test framework and run the appropriate commands.
- **Create /deploy skill** — A `.claude/commands/deploy.md` skill for the target repo that handles deployment to the target environment (build, push, deploy, verify health). Should match the project's infrastructure (e.g. Cloud Run, Vercel, AWS, etc.) and include smoke tests post-deploy.

These go in the first sprint — they're needed as soon as there's code to test and deploy.

Run issue creation in an **issue-authoring worker** (contract: `docs/worker-contracts.md#issue-authoring-worker`) to keep the orchestrator context clean. *Claude Code adapter:* `subagent_type: "general-purpose"`. The worker creates each issue through the tracker interface, `"${CW_PY:-python3}" "$CW_HOME/scripts/tracker.py" --repo-root "$TARGET_REPO" create "$owner_repo" --title ... --body ... --label ... --disclose-ai` (never `gh` directly for issues; `docs/tracker.md`), and uses `gh label create` for any new labels.

### Step 9: Report

Present the user with:
1. Link to the ARCHITECTURE.md commit
2. Summary of issues created (count by group, with issue numbers/URLs)
3. **Selected patterns** (if any) — the chosen set with their trust bindings; note that `/architect` will fold their invariant clusters into the relevant epics
4. Suggested next steps:
   - `/design owner/repo` to produce the product design (mockups → human choice → `docs/design/`) — for any product with a UI, run this before architecting epics
   - `/plan-epic owner/repo` to group issues into an epic with dependency ordering
   - `/architect owner/repo --epic "Epic: [Name]"` to define contracts and invariants
   - `/implement owner/repo#N` to start building

## Key Principles

- **This is a conversation, not a checklist.** The brainstorming should feel natural. Skip steps that aren't relevant, go deeper on topics that matter.
- **User decides, AI advises.** Present options and trade-offs. Don't railroad into a specific stack.
- **Multi-AI consultation adds genuine value.** Different models catch different things. The synthesis is more valuable than any single review.
- **Capture everything.** Architecture decisions, session summary, and AI reviews are all persisted. Nothing should be lost if the session ends.
- **Issues should be actionable from day one.** Each issue should have enough context that someone (human or AI) could pick it up and start working without additional conversation.
