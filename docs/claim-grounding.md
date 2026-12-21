# Claim grounding

`check_claims.py` implements the file-based claim graph in #486. It checks prose
against captured evidence with independent voices from the `verifier` provider
role. The default required voices are the Claude and Codex families; DeepSeek is
an optional third voice. `claim_extractor` selects the model extraction pass.
Provider family declarations are trusted configuration, not model self-reports.

```bash
"$CW_PY" "$CW_HOME/scripts/check_claims.py" --self-test
"$CW_PY" "$CW_HOME/scripts/check_claims.py" "$TARGET_REPO/docs/research.md" --repo "$TARGET_REPO"
# Explicit blocking request; requires a passing gate-validation record too:
"$CW_PY" "$CW_HOME/scripts/check_claims.py" "$TARGET_REPO/docs/research.md" --repo "$TARGET_REPO" --gate
```

Report-only exits 0 after a completed report, including an adverse report. A read
or pipeline infrastructure failure exits 2. `--gate` exits 1 for any ungrounded
claim, extraction error, unavailable required family, or empty claim set. For a
clean artifact it additionally requires `check_gate_validation.check()` to
validate `validation/check_claims.json` beneath the target's resolved quality
meta; missing/stale authority exits 2. A zero report-only exit is never readiness.

## Stages and file contract

Meta paths come from `artifacts.Resolver`, including sidecar elections and domain
scope. Each artifact has a directory beneath `quality/claims/`, named with its
slug and a digest of its repo-relative path. Independent artifacts cannot collide
just because their basenames match. The graph writes:

1. `extraction.json`: artifact digest, raw model extraction, union claims, errors.
   Every deterministic number, date, quantity, URL, quote mark and `file:line`
   match retains its text and character offset. A model cannot delete those
   matches. Deterministic fallback claims retain the whole line; the model adds
   atomic verbatim spans and supplies their semantic types, including causal
   and capability assertions. Keywords such as "we use" do not classify a
   claim or override the model's type. This conservatism can duplicate a
   proposition and can flag headings or bibliography lines. The report
   denominator is **extracted claims**, not unique real-world
   propositions. Model-only claims without numeric/reference triggers still rely
   on model recall. Plain and curly quotation marks are covered, including
   apostrophes; unit/date recognizers are supplemental to numeric coverage.
2. `snapshots.json`: every cited source's retrieval outcome. URLs are fetched on
   each run; text/HTML/JSON/XML bodies are captured, with scripts/styles removed
   from the HTML evidence excerpt. Repo files support `path:line` and
   `path:first-last`. Markdown reference links resolve their definitions. Missing,
   oversized, binary, out-of-repo, self-cited and inaccessible sources fail closed.
   Nothing is silently truncated. Explicit bounded captures can represent other
   source formats. Snapshots are evidence at capture time, not a guarantee that
   an author, website or dataset is truthful.
3. `votes.json`: independent raw structured votes keyed by claim ID. Each voice
   receives the identical prompt containing only the claim and snapshot text;
   no author draft, rationale, other votes, or per-provider lenses. Live adapters
   run in separate empty scoped repositories. A provider error is an error vote.
4. `claims.json`: the joined report described below. Adjudication is local code.
   Two **required**, available, declared families are mandatory. Every required
   voice must support the claim and quote a nonempty span present verbatim in an
   individual stored excerpt. A valid contradiction makes it `false`; divergent
   judgments make it `disputed`. Uniform partial support is `partly`; no relevant
   evidence is `disputed`; missing/malformed voices or invented spans are
   `unverified`. Optional errors do not replace required votes; valid optional
   contradictions and disagreements count. Silence never supplies a vote.
5. `report.md`: verdict counts with denominators and one line per claim.
   Disputes become deduplicated questions in `direction_gate.py`'s ledger.
   Re-running does not manufacture repeated questions for identical evidence.

Capability-of-us claims need evidence inside the target repo (a file, test,
config value or repo-backed dataset). A remote website alone cannot ground them.
The extractor may use only sources the author cites alongside that claim; it
cannot borrow a citation from an unrelated line. Put citations on the same line
as the statement, or use Markdown reference links. No citation is `unsourced`.

### `claims.json`, schema version 1

| Field | Meaning |
| --- | --- |
| `schema_version` | Integer `1` |
| `artifact`, `artifact_sha256`, `target_sha` | Repo-relative artifact, exact content digest and resolver's version stamp |
| `scanner_version`, `fingerprint` | Scanner/dependency digest and scanner-plus-provider-config digest |
| `required`, `families` | Required provider names and their trusted configured families |
| `errors` | Extraction/configuration errors; any error prevents a clean result |
| `claims` | Array of claim records below |
| `snapshots` | Map of author-cited source identifier to snapshot record below |
| `counts`, `total`, `ok` | All seven verdict counts, denominator, and nonempty all-grounded result |

A claim record has `id` (`CLM-<artifact>-<n>`), `text`, `type`, `sources`,
`line` (one-based), `anchors` (`type`, `text`, zero-based `offset`), `cache_key`,
`votes`, and `verdict`. Types are `number`, `date`, `quantity-with-unit`,
`citation`, `quotation`, `causal`, and `capability-of-us`. Content identities
retain their IDs across reruns, including insertion of other claims. Changed
claim identities receive new sequence numbers.

A retrieved snapshot has `status: retrieved`, `kind`, `sha256` and `path` for
raw bytes, `excerpt`, `excerpt_sha256`, `excerpt_path`, `retrieved_at` (UTC),
and where applicable `repo_path`, `final_url`, and the source `request`
descriptor. Stored paths are relative to the artifact's meta directory.
Unretrievable snapshots have `status: unretrievable` and an error category.

A vote has `provider`, `family`, `model` (nullable configured override),
`prompt_sha256`, `status` (`ok` or `error`), and either `verdict`/`quote` or an
error category. Model verdicts are `supported`, `partly`, `contradicted`, and
`not_in_source`; they are distinct from final claim verdicts.

Verdict reuse binds claim text/type, source descriptors and captured bytes,
excerpt, scanner dependencies, and provider configuration. Sources are fetched
again before reuse. Invalid/error votes are retried. Cached final verdicts are
never trusted: votes are adjudicated again. These files are local evidence, not
signed attestations; an actor able to rewrite votes and all matching hashes can
forge them. Keep evidence storage under the same trust controls as run outputs.

## API responses and datasets

`--sources descriptors.json` maps explicit author citations to retrieval
instructions. HTTP API responses use GET; SQLite queries execute read-only.
Other APIs and dataset systems need a repo capture file with its query/request
recorded, rather than a made-up retrieval success. Never put credentials in
citations or descriptors.

```json
{
  "source:counts": {"kind": "dataset", "path": "data/counts.db", "query": "SELECT count(*) AS total FROM items"},
  "source:status": {"kind": "api", "url": "https://example.org/api/status"},
  "source:capture": {"kind": "file", "path": "evidence/status.json"}
}
```

Snapshots may hold sensitive material or third-party copyrighted text. Keep them
in the target's approved meta store; do not publish them merely to publish a
validation summary.

## Facts, reports and readiness

Facts consumers call `check_claims.load_grounded(artifact, repo=target)` to load
only grounded claims. The loader verifies the current artifact/config/scanner
and snapshot bytes and re-adjudicates votes. A forged `ok` or claim `verdict`
does not authorize a fact. Missing/stale/incomplete reports raise. Refresh the
check to establish source currency; loading measures the stored capture.

The business-consultant workflow and `templates/research-worker-brief.md`
require the graph and its counts before presenting a report. Briefings, tenders
and submissions use the same brief. A report-only result is labeled accordingly;
it cannot mark a document ready. After validation promotion, `--gate` must
succeed before readiness. PR test-result assertions cite the actual captured run
output rather than the author's summary.

## Validation and rollout slices

The offline `--self-test` runs seven planted defect classes through the real
pipeline with transport fixtures: wrong number, fabricated citation, irrelevant
citation, misattributed quote, stale date, author echo, and capability without
repo evidence. A clean control must also ground. This proves that the mechanics
consume adverse votes, enforce quote provenance and reject missing evidence;
it **does not measure model semantic accuracy**. `make test` runs it first.

This engine slice includes extraction, retrieval, two-family adjudication,
reports, cache reuse, facts loading and workflow calls. The live trial summary
is `docs/claim-grounding-validation.json`. Missing model access must remain an
explicit incomplete trial, never invented precision or a passing validation.

The next promotion slice reruns the two real research notes and their planted
mutations with two available families, expands clean/defect corpora, reports
precision and escapes, and journals the full `docs/gate-validation.md` protocol.
Only then can ready-to-send workflow invocations gain blocking authority. The
remaining adoption slice connects any application-specific facts loaders and
outward-document publishers to this public engine. No target-specific loaders
or publishers are invented here, and #486 remains open until promotion and
adoption evidence are complete.
