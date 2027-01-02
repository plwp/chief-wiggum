# Reviewer repository read scope

`consult_ai.py ... --cwd CHECKOUT` tells repository-reading seats to read,
search and list only that checkout. Parent directories, sibling checkouts,
home directories, exports and symlinks escaping the checkout are outside the
review scope. Repository instructions and reviewer plans cannot expand it.
Missing context must be reported instead of discovered elsewhere.

The boundary applies to direct tool calls, role consultations and the review
pipeline. The pipeline inlines its diff if its output directory is outside
the checkout; it never asks a scoped reviewer to open an external diff file.

## Enforcement

Each result in the role manifest carries `repo_scope`:

- `scope: enforced`: Codex uses a custom read permission profile granting the
  exact checkout and the provider's minimal system runtime paths. The native
  sandbox executable itself is also readable when installed outside system
  paths. Commands have no network access and cannot request escalation. The
  legacy `--sandbox read-only` flag is deliberately absent: it grants broad
  reads and overrides permission profiles. User configuration is ignored and
  strict configuration validation rejects unsupported versions. Claude CLI
  uses restricted mode with only Read, Glob and Grep, no MCP servers, and no
  permission prompts. Vertex's existing bounded file/image retrieval checks
  resolved paths before reading; the model has no local tool loop.
- `scope: requested`: Gemini CLI and the interactive delegate receive the
  boundary instruction; these adapters do not provide an enforced read fence.
- `scope: none`: no checkout scope was applied or the caller supplied no scope
  evidence. Prompt-only providers have no repository tools.

Codex requires a CLI supporting permission profiles, `--ignore-user-config`
and `--strict-config`. Claude requires `--restricted`. Unsupported versions
fail; they never silently fall back to broader access. System runtime reads
and provider authentication/configuration by the trusted launcher are distinct
from repository reads by the reviewer.

The transcript audit records outside references for every seat. In a direct Codex
consult it is a record only: the sandbox blocks the read itself, so a finished
answer is kept.

See the upstream [Codex permission profile specification](https://learn.chatgpt.com/docs/permissions)
for platform support and the minimal runtime allowance.

## Post-run audit

`root` records the resolved checkout. `audit: observed` means a tool trace was
available; `unavailable` explicitly means it was not. Neither value claims a
complete operating-system read log. `outside_reads` lists resolved paths and
whether each appeared in a command or response, including reviewer plans.
References and attempts are reported even if the sandbox denied the read.
No file contents or raw tool output are copied into the audit.

Codex command events and Claude tool events are inspected, as are affirmative
reviewer read plans (for example, `Plan: inspect ../sibling`). Ordinary response
prose, routes, forbidden-path mentions and operator repro examples are not read
evidence. Explicit absolute, home-relative and parent-relative command operands
are checked; common read commands also resolve plain relative filenames to
catch symlink escapes, including later commands in a compound expression. Simple
`cd` commands adjust the audit base within that expression. Search patterns,
glob options and sed/awk programs are distinct from file operands; their `-f`
files are still audited. This is a conservative diagnostic, not a shell
interpreter: computed paths, executed scripts and missing/truncated traces
can hide reads, as can read intentions not expressed in a recognized plan form. The
native fence provides prevention where supported; the audit cannot make a
prompt-only boundary safe against an adversarial reviewer.

Response-plan extraction with the `_PLANNED_READ` regex (R-llm-first): LLM tried: a tool-free Claude Fable 5.2 call matched the existing extractor on all 16 synthetic responses in 9.81 seconds. Did not fit: the audit runs locally even on a failed consult. A model would add a provider round trip, token usage, and a dependency on provider availability to that path.

An outside reference/read fails the consult without retry, including when
found in an optional seat. It remains in the manifest on failure. A direct
`--output response.md` invocation writes `response.md.repo-scope.json`; without
`--output`, the audit is printed to stderr. Audit files can contain local
paths and belong with private run artifacts, never public review fixtures.
Cached reviews retain their scope evidence; repository readers with missing
scope evidence or evidence for a different checkout run again.
