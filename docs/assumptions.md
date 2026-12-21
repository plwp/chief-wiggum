# Agent assumptions in planning

An agent's guess must never become a requirement through repetition. Keep one
`assumptions.json` in each resolved epic directory. The seed, plan-epic and
architect workflows create it even when empty, then record every guess used.
Resolve locations through `scripts/artifacts.py`, including sidecar elections.

Use `templates/assumptions.json` for an entry: a stable `ASM-<epic>-NNN` id,
plain-language `statement`, originating `agent`, `date` (`YYYY-MM-DD`),
`used_in` (artifact/brief/code locations), a falsifiable `data_test`, and the
`settling_question`. Keep `class: agent` and `status: unverified`. If data cannot
settle it (such as a product name), explain why and identify the human evidence
needed. Never infer a name from an email domain, device size from a mock, or
a limit from a familiar industry pattern.

Before using a proposed rule, compare it with customer words and available
target data. A real stay longer than a proposed maximum disproves that maximum:
record the contradiction and correct the plan. Only ask for clarification when
the customer's own statements conflict or a word has two reasonable meanings.
Code disagreeing with a clear requirement is a bug to fix.

Assumptions never block work. They are not `TBD:`/`UNRESOLVED:` markers, ticket
dependencies, approval requests or direction-gate questions. Preserve uncertainty
in briefs and continue supported work. An ASM is not permission to invent money
or behaviour rules: leave unsupported decisions unapplied and report options
through the existing hand-back process while continuing independent work.

## Ledger and citations

```bash
"${CW_PY:-python3}" "$CW_HOME/scripts/assumptions.py" init --repo "$TARGET_REPO" --epic "$EPIC_SLUG"
```

This prints the resolved ledger path, preserving existing entries on reruns.
Write actual guesses into its list; an empty file is insufficient when planning
used a guess. Persist it with the epic artifacts: commit embedded files, retain
sidecar files outside the target tree. Respect the target's domain scope.

Cite provenance or an ASM locally wherever a rule/limit/default is used:

```markdown
Limit: Stays last at most fourteen nights. [ASM-booking-001]

### BR-booking-001 — Long stays are allowed
Provenance: customer requirements.md#stay-length
```

Source annotations apply inline or to the immediately following declaration:

```python
# @cw-assumption ASM-booking-001
MAX_STAY = 14

# @cw-provenance customer: requirements.md#device
DEFAULT_DEVICE = "phone"
```

For formal models use their existing `derived_from` array:
`{"type": "assumption", "ref": "ASM-booking-001"}`. Real provenance keeps its
existing types (`user_input`, `decision`, `observed_fact`, `api_doc`, etc.).
For other JSON config put `"assumption": "ASM-booking-001"` or
`"provenance": {"type": "customer", "source": "requirements.md#stay-length"}`
on the rule's own object. Other provenance types are `human`, `observed_fact`,
and `api_doc`. Empty provenance is not evidence.

`check_traceability.py` reports `unprovenanced_claims` and `assumption_errors`
in JSON/text, always report-only, including under either `--gate`. An LLM finds
claims in prose; the checker validates their locations and local citations.
Invalid/missing ASM ids do not supply provenance.
Source scans use supported extensions plus JSON, honor domain scope and
`--changed-since`, and exclude nested checkouts; epic artifacts are read in full.

### Prose review by the planning LLM

After authoring or changing the planning artifacts, the seed, plan-epic,
architect, implement and close-epic agents perform this review themselves. It
uses the agent already running the workflow, without requiring another model
service or launching another worker. Read **all** prose, including unlabelled
stay caps, device/layout choices and product names, against customer words and
the ledger. Do not narrow candidate sentences by keywords.

Set `$REVIEW_EPIC_DIR` to the directory being checked (`$EPIC_DIR` normally,
`$CW_TMP` for architect's staged artifacts), then export the complete input:

```bash
ASSUMPTION_REVIEW_TMP=$("${CW_PY:-python3}" "$CW_HOME/scripts/env.py" tmp)
"${CW_PY:-python3}" "$CW_HOME/scripts/check_traceability.py" "$REVIEW_EPIC_DIR" \
  --write-assumption-review-input "$ASSUMPTION_REVIEW_TMP/input.json" --format json
```

Read the exported JSON and follow its `instructions` as the LLM. Write
`$ASSUMPTION_REVIEW_TMP/review.json` with one entry for **every** input file:

```json
{"files": [{"file": "rules.md", "sha256": "copy the input hash",
  "claims": [{"line": 1, "end_line": 1}]}]}
```

Each span uses inclusive, 1-based lines and contains one claim and only its own
citations. Use `claims: []` when a file contains no claims. Keep both review
files outside the epic tree. Pass `--assumption-review` to the subsequent
traceability command, preserving its source, scope and gate arguments:

```bash
"${CW_PY:-python3}" "$CW_HOME/scripts/check_traceability.py" "$REVIEW_EPIC_DIR" \
  --assumption-review "$ASSUMPTION_REVIEW_TMP/review.json" --format text
```

The checker uses those spans for prose discovery, then checks ASM validity and
provenance locally. It verifies each file hash, complete inventory and line
bounds; a changed file requires a fresh review. Missing, malformed or stale
review files produce a report-only warning and fall back to explicit declaration
checks. If the LLM review cannot be exercised, report it as unexercised and
continue supported work. Never treat that fallback as semantic coverage.

Without a review, the scanner only recognizes the explicit `Rule:`, `Limit:`
and `Default:` declaration syntax and BR/CTR/INV headings. Structured JSON
objects and source/config assignments use the existing naming convention:
max, min, maximum, minimum, limit, default or rule (snake_case/camelCase).
Those are declaration lookups, not a way to interpret arbitrary prose. JSON
locations include object pointers; their line is 1.

LLM tried: on 2026-12-21 the implementing Codex session read a ten-line synthetic
planning file through this export/review/check handoff. It selected both
unlabelled 14-night caps, a tablet choice, a product name, an unlimited-stay
rule and a landscape default; it excluded the test-reference bullet and two
ordinary prose lines. The checker reported the four uncited claims, accepted
the valid ASM/customer citations and exited 0 under soundness. Adopted: the
planning LLM performs prose discovery; no regex or keyword classifier substitutes
for it. This was a small handoff trial, not a measured semantic recall claim.

The review checks declared provenance, not its truth. Reviewers must compare
actual sources, target data and ledger; neither the LLM nor the declaration
checks prove every hidden rule was found.

## Supersession and briefs

A contradicting customer statement or human decision immediately supersedes an
ASM. Preserve its original entry, agent/date and `class: agent`; cite the actual
decision with a dated `superseded_by`:

```bash
"${CW_PY:-python3}" "$CW_HOME/scripts/assumptions.py" supersede "$EPIC_DIR" ASM-booking-001 \
  --by customer --source "decisions.md#stay-length" --decision "Long stays are allowed; remove the cap."
"${CW_PY:-python3}" "$CW_HOME/scripts/assumptions.py" brief "$EPIC_DIR"
```

Never invent a human decision. The command records supplied evidence, it does
not authenticate the author. Update every `used_in` artifact, constraint, test
and brief that copied the old claim. The checker reports remaining references
to superseded ASMs. Already superseded entries cannot be overwritten.

Approach, synthesis, implementation and review briefs include the rendered
ledger. Every ASM-backed fact is **UNVERIFIED**, even if several agents repeat
it or it appears in a contract. Superseded claims include the replacement
decision and a reminder to update stale uses.

At epic close, review each entry against real data and later customer/human
decisions. Record data tests actually run and their results, supersede
contradicted entries and update stale uses. List remaining unverified entries
and unexercised probes in the close report and retrospective. An unanswered
settling question, unrun data test or nonempty ledger never blocks close.
