# Decision: retain gate CLI duplication (#451)

Accepted on 2026-12-19: keep the repeated gate CLI and outcome scaffolding
local to each gate. The acceptance entries in
[debt-acceptances.json](debt-acceptances.json) label the measured clone classes
in fresh `debt_inventory.py` output. This settles the documentation/acceptance
option in [#451](https://github.com/plwp/chief-wiggum/issues/451).

## Why the copies stay

The repeated argument parsing, format dispatch, best-effort `factory_log`
emission, and error/findings/report-only exit ladder are small and stable.
They encode the same policy, so duplication creates a real risk: a fix to one
copy can miss another. The applicability/outcome properties carry the same
maintenance cost. This is accepted debt, not a claim that copying is free.

A shared helper deciding outcomes or exit codes would become a
finding-affecting dependency of every importing gate. Under INV-fh-005 and
CTR-fh-041 it must enter each gate's `scanner_version`; an edit would stale
all those validation records together. Revalidation requires re-running
seeded trials and clean-corpus checks, not replacing stored hashes. Some
gates still require manual replay: `check_architecture` has no
`replay_seeded_trial`/`replay_clean_corpus` implementation. See
[gate-validation.md](gate-validation.md).

The six-record coupling described in #451 is therefore a cost of extraction,
not a reason to omit the dependency from a hash. Gate-specific inputs and
coverage also differ: CLI similarity does not establish identical authority.
Extracting only argparse/rendering would leave much of the duplication and
require defending another dependency boundary. For this small scaffold,
independent validation outweighs the saved lines.

No gate implementation or validation record changes as part of this decision.
The acceptance overlay is confined to the report-only debt inventory; it
grants no blocking authority and does not satisfy remediation verification
as a resolution or a grandfather waiver.

## Scope of acceptance

A fresh production clone scan on 2026-12-19 still found the reported
`DEBT-41e6e5e452`. The current inventory has additional overlapping classes;
the table below records the high-severity CLI/outcome scaffolding covered by
this decision, including usage/documentation overlaps. Contract traversal,
scanner algorithms, and unrelated repeated code remain unaccepted.

Acceptance matches the content-derived `DEBT-` ID and the exact sorted member
file list, including multiplicity. Moving lines preserves acceptance;
changing content, moving a member to another file, or adding another copy
requires fresh triage. The locations below are observations, not selectors.
Accepted items remain in `items`, severity totals, and top-item ranking, with
`accepted: true` plus the reason and decision reference in JSON and an
`[accepted]` label in the text report. No generated `debt.json` baseline is
committed.

| Class | Accepted span | Members at measurement |
| --- | --- | --- |
| `DEBT-3237919698` | Argument parsing and format/gate options | `scripts/check_behavioral_eval.py:379`, `scripts/check_boot_and_hit.py:477`, `scripts/check_external_smoke.py:487`, `scripts/check_fixture_provenance.py:353` |
| `DEBT-41e6e5e452` | JSON/text dispatch and telemetry | `scripts/check_behavioral_eval.py:403`, `scripts/check_boot_and_hit.py:504`, `scripts/check_external_smoke.py:511` |
| `DEBT-6c03ca8aff` | CLI usage, exit-code documentation and imports | `scripts/check_behavioral_eval.py:75`, `scripts/check_boot_and_hit.py:73`, `scripts/check_fixture_provenance.py:67` |
| `DEBT-71e5b22399` | Gate/scanner-version argument setup | `scripts/check_architecture.py:860`, `scripts/ci_scaffold.py:232`, `scripts/saas_gate.py:618` |
| `DEBT-7abd1bf8f2` | Best-effort telemetry and exit ladder | `scripts/check_behavioral_eval.py:419`, `scripts/check_boot_and_hit.py:520`, `scripts/check_external_smoke.py:527`, `scripts/check_fixture_provenance.py:390` |
| `DEBT-8052b4b48c` | Report-only CLI rollout documentation | `scripts/check_behavioral_eval.py:66`, `scripts/check_boot_and_hit.py:63`, `scripts/check_external_smoke.py:70` |
| `DEBT-85260b1b01` | Telemetry import and caught-count setup | `scripts/check_budget_tree.py:707`, `scripts/check_single_writer.py:1502`, `scripts/check_traceability.py:1531` |
| `DEBT-aff97b0473` | Report-only rendering and CLI entry point | `scripts/check_behavioral_eval.py:365`, `scripts/check_external_smoke.py:473`, `scripts/check_fixture_provenance.py:340` |
| `DEBT-b9ab5f45b0` | Outcome and measured-property boundary | `scripts/check_behavioral_eval.py:160`, `scripts/check_boot_and_hit.py:177`, `scripts/check_fixture_provenance.py:159` |
| `DEBT-c532684055` | Text dispatch and telemetry setup | `scripts/check_behavioral_eval.py:412`, `scripts/check_interface_provenance.py:370`, `scripts/check_single_writer.py:1499`, `scripts/check_traceability.py:1528` |
| `DEBT-ceaf499a41` | Best-effort telemetry setup | `scripts/check_architecture.py:816`, `scripts/check_budget_tree.py:704`, `scripts/check_instrumentation.py:382` |
| `DEBT-e46b9a840e` | Format dispatch and telemetry setup | `scripts/check_budget_tree.py:702`, `scripts/check_dst_readiness.py:603`, `scripts/check_unresolved.py:272` |

## Maintenance and re-open criteria

When changing this scaffold, check the corresponding copies and run their
affected CLI/outcome tests, including `tests/test_gate_exit_modes.py`. Keep
gate-specific behavior explicit; acceptance is not permission for divergence
from the gate contract. New content or member sets remain ordinary findings
until reviewed and documented.

Re-open extraction if fixes repeatedly miss sibling gates, scaffolding grows
substantially, or mechanical validation replay makes shared invalidation
cheap. A future extraction must include the helper in every importing gate's
hash inputs and re-derive all affected records through their actual trials.
