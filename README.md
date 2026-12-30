# Chief Wiggum

Chief Wiggum is a set of Claude Code commands and Python checks that take software work from requirements to a reviewed pull request, with the tests written before the code. It suits a developer who already uses Claude Code and git, works on a project with tests, and wants the plan, the checks and the evidence written down as the work goes. It does not suit someone looking for a hosted product, a quick one-off patch or a supported tool. It is published as-is under the [MIT licence](LICENSE), with no promise of support, and it changes when our own work needs it to.

**See a real result first:** [the closing record of one epic built on this repository](docs/epics/epic-factory-hardening/retrospective.md), written by `/close-epic`. It lists what shipped, which checks failed on the first pass, how they were fixed, and what was still open.

## Why This Exists

- Most AI coding workflows optimise for fast patches, not for system quality, traceability, or safe delivery.
- Chief Wiggum adds explicit contracts, multi-model consultation, worktree isolation, independent verification, and GitHub-integrated shipping steps.
- The goal is not "let the model code unsupervised". The goal is a repeatable engineering workflow that still holds up under review.

## Benchmarks

Chief Wiggum is evaluated black-box against public end-to-end benchmarks (the framework sees only the task input; held-out tests grade the output). Full methodology and per-task results are in [`benchmarks/`](benchmarks/).

| Benchmark | Metric | Chief Wiggum | Best published baseline |
|---|---|---|---|
| [E2EDev](https://github.com/SCUNLP/E2EDev) (46 web-app tasks) | Test Accuracy | **67.1%** | 69.4% (Claude-Haiku 4.5 + GPT-Engineer) |
| E2EDev | Requirement Accuracy | **52.9%** | 53.8% |
| [SWE-bench Verified](https://www.swebench.com/) (random 20-instance subset) | Resolved | **15/20 (75%)** | ~60–75% (full 500) |

Notes: backbones differ across rows, so comparisons are directional. E2EDev's 18%→67% gain came from general engineering principles now shipped in `/implement` (no native dialogs, follow demonstrated conventions, complete components), not benchmark-specific tuning — see the [E2EDev report](benchmarks/e2edev-report.md). The SWE-bench figure is a seeded random 20-instance subset of Verified (high variance at N=20, ~±19pp); a full 500-run is compute/disk-bound on a laptop under x86 emulation. Details + per-instance results in the [SWE-bench report](benchmarks/swebench-report.md).

## Core Capabilities

- **Epic planning**: group issues into execution waves with dependency and integration-risk analysis
- **Architecture**: define contracts, invariants, state machines, ADRs, and integration tests before implementation
- **Implementation**: run a TDD loop with Codex, Gemini, and Opus as inputs rather than a single-model guess
- **Verification**: require static analysis, test execution, browser validation, and structured review before shipping
- **Shipping**: generate PRs with architecture context and supporting artifacts

## Quick Start

Used on Linux and macOS. Not tested on Windows.

### 1. Get it

You need `git` and Python 3.11 or newer (`python3 --version`). Clone it anywhere you like:

```bash
git clone https://github.com/plwp/chief-wiggum.git
cd chief-wiggum
export CHIEF_WIGGUM_HOME="$PWD"
```

`CHIEF_WIGGUM_HOME` tells the commands where your clone is. Add the export to your shell profile to keep it for the next terminal.

### 2. The smallest thing you can run

No account, API key or AI model is needed, and there is nothing to install:

```bash
python3 "$CHIEF_WIGGUM_HOME/scripts/debt_inventory.py" --repo . --out "$HOME/cw-first-run"
```

This reads the repository in the current directory and prints a list of repeated code, unused code, leftover TODO markers and weak tests, each with a file and line. The first run is on Chief Wiggum's own code. To try it on your project, `cd` there and run the same command. The full list is in `~/cw-first-run/debt.json`.

Keep the `--out`: without it, the result is written into the project as `docs/quality/debt.json`. If Node.js is installed, the repeated-code check downloads the public `jscpd` tool from npm and runs it on your machine. Without Node.js that check is reported as not run.

### 3. Use the commands in Claude Code

You also need:

- [Claude Code](https://code.claude.com/docs/en/setup), installed and signed in
- the [GitHub CLI](https://cli.github.com/), signed in with `gh auth login`. An account that can read your project is enough for `/adopt`. Commands that create issues, milestones, branches or pull requests need an account with write access to it.

Set up Chief Wiggum's own Python environment once, then check it. On Debian or Ubuntu, `python3 -m venv` may ask you to install the `python3-venv` package first.

```bash
python3 -m venv ~/.chief-wiggum/venv
~/.chief-wiggum/venv/bin/python -m pip install -e "$CHIEF_WIGGUM_HOME"
~/.chief-wiggum/venv/bin/python "$CHIEF_WIGGUM_HOME/scripts/check_deps.py" --for core --provider claude-code
```

The last line of the check should say `0 missing`. Items marked `OPTIONAL` or `NOT SET` belong to steps you have not asked for yet.

Then go to your project, choose to keep Chief Wiggum's records out of it, and start Claude Code with the commands loaded:

```bash
cd /path/to/your-project
~/.chief-wiggum/venv/bin/python "$CHIEF_WIGGUM_HOME/scripts/artifacts.py" elect . --mode sidecar --backing local
claude --add-dir "$CHIEF_WIGGUM_HOME"
```

Inside that session, start with `/adopt owner/repo`. It runs your project's own tests, so start Claude Code from a shell where they already work. It records which tests pass today and what is already untidy, outside your repository. `/create-issue`, `/plan-epic` and `/ship` need no other tools, but they do need write access to the project on GitHub.

`--add-dir` loads the commands for that session and gives Claude Code access to the clone. It changes no settings file. To update later, run `git pull` in the clone.

### 4. What the other steps need

You do not need any of these to start. Each is needed only for the commands beside it.

| Tool | Needed for |
|------|------------|
| [Codex CLI](https://github.com/openai/codex), signed in | The second model in `/seed`, `/architect`, `/implement`, `/implement-wave` and `/close-epic`. As configured, these stop without it. |
| Playwright and its Chromium browser | The screenshots in `/design` |
| Google Cloud project with Vertex AI | The design critique in `/design` (`--skip-critique` leaves it out) |
| Gemini CLI, signed in | `/stitch-audit --trace`, and `/close-epic` when the stitch audit it runs has findings |
| `ffmpeg` and `openai-whisper` | `/transcribe` |
| An Anthropic API key and the `browser-use` package | Browser checks in `/implement` (`--skip-browser-use` leaves them out) |
| `tmux` | The optional second Claude session used as an extra reviewer |

Ask the checker which profiles a command uses, then pass its answer back to `check_deps.py`:

```bash
~/.chief-wiggum/venv/bin/python "$CHIEF_WIGGUM_HOME/scripts/check_deps.py" --recommend --workflow implement
```

For `/design`, this installs Playwright, Chromium and the Vertex AI packages, then stores your Google Cloud project name in the system keyring. The last line needs the [gcloud CLI](https://cloud.google.com/sdk/docs/install) and signs you in to Google Cloud:

```bash
~/.chief-wiggum/venv/bin/python "$CHIEF_WIGGUM_HOME/scripts/install_deps.py" --tool playwright
~/.chief-wiggum/venv/bin/python "$CHIEF_WIGGUM_HOME/scripts/install_deps.py" --vertex
~/.chief-wiggum/venv/bin/python "$CHIEF_WIGGUM_HOME/scripts/keychain.py" set GOOGLE_CLOUD_PROJECT
gcloud auth application-default login
```

With `--skip-critique`, only the first line is needed.

Which model does which job is set in `config/providers.json`.

## Using It at Work

### What it writes into your project

| | Default (`embedded`) | After `elect . --mode sidecar` |
|---|---|---|
| Epic contracts, test and quality records, debt lists | Committed under your project's `docs/` | Kept in `~/.chief-wiggum/meta/<owner>/<repo>/` on your machine |
| Code, tests, and any CI file you accept | In your project | In your project |

Run the `elect` line in step 3 **before** any other command. `artifacts.py show .` prints where records will go. [docs/sidecar.md](docs/sidecar.md) has the detail.

Sidecar mode does not hide everything:

- `/seed`, `/design`, `/architect`, `/business-consultant` and the tutorial commands still write some documents into the project, such as `docs/domain-context.md`, `docs/design/` and `docs/compliance/`. Read `git status` before you commit.
- `/setup` can offer to add a CI file.
- Issues, milestones, branches and pull requests are created on your project's GitHub, under your account. Commits and pull requests carry a line saying they were made with an AI system.

Working copies, logs and caches go in `~/.chief-wiggum/`.

### What it sends, and to whom

Chief Wiggum has no server of its own and sends us nothing. The commands use the accounts you signed in with, so your employer's agreement with each provider is the one that applies. Check that you may send the project's code to a provider before you run a command that uses it.

| Goes to | What | When |
|---------|------|------|
| Nobody | | The smallest run above. Its only download is `jscpd` from npm, when Node.js is installed. |
| Anthropic | Whatever Claude Code reads: your prompts, tickets, code and command output | Every slash command |
| OpenAI, through Codex | The ticket, the plan or the change, plus any file Codex opens in the checkout | `/seed`, `/architect`, `/implement`, `/implement-wave`, `/close-epic`, and as an optional extra in `/design` |
| Google, through Vertex AI | Design screenshots and the critique prompt | `/design` |
| Google, through the Gemini CLI | The repository name, the feature keyword, everything the audit extracted about that feature's data (such as field names, types and file paths), the full list of findings, and the commits (with their authors), pull requests and issues behind them. Gemini can also open source files in the project itself. | `/stitch-audit --trace`, and `/close-epic`, when the audit has findings |
| OpenRouter, which passes it to the model's host | The text being checked and its evidence | Only if you store an `OPENROUTER_API_KEY`: the claim checker's optional third voice, or the `divergence` role when you ask for it |
| OpenAI or ElevenLabs | The narration script | `/tutorial-video`, when you store that key |
| GitHub | Issues, comments, branches and pull requests | Planning and shipping commands |

`/transcribe` runs Whisper on your machine; the transcript is then read by Claude Code. `/reflect` drafts issues for **this public repository** and asks before filing them: do not approve one that describes a private project. API keys are kept in your system keyring.

### Two people on one project

Each person needs their own clone, their own setup from step 3, their own sign-ins, and write access to the project on GitHub.

- **Embedded mode** is the simpler choice for two people. The records are in the project, so both get them with `git pull`.
- **Sidecar mode** keeps records on one machine. Nothing is shared for you, and `--backing git` only notes your intention: it does not create a repository. You can make `~/.chief-wiggum/meta/<owner>/<repo>/` a private git repository and have the second person clone it to the same place. Both need the same `origin` for the project, because the folder name comes from it. `docs/quality/ratchet.json` in that folder holds the first person's home directory in several places: `epic_docs`, and the `cmd` and `report` of each test suite that `/adopt` set up. The second person must replace every one with their own home directory. Otherwise the contract check finds nothing to compare, and the test run writes to a path that is not on their machine. Keep that edit on your own machine: if you push it, the first person's copy stops working.

On GitHub Issues there is no lock on a ticket. Assign yourself before you start `/implement`, so two people do not run it on the same one.

## Other Ways to Install

### Portable Skills

Harness-portable skills are stored under `skills/`. The umbrella **`skills/chief-wiggum`** skill packages the whole SDLC loop: a short `SKILL.md` routes to per-workflow references under `references/workflows/` (loaded on demand), with Codex metadata isolated in `agents/openai.yaml`. The workflow references are the same canonical bodies the Claude Code `.claude/commands/` adapter uses (single source of truth), so the two stay in sync.

Install paths — the skill runs from the repo checkout (symlink the skill directory; do not copy, as the references are repo-relative symlinks):

- **Claude Code** — start it with `--add-dir` (above); the slash commands and the skill share the same workflow bodies.
- **Codex** — symlink the skill into Codex's skill discovery path:
  ```bash
  ln -sfn "$CHIEF_WIGGUM_HOME"/skills/chief-wiggum ~/.codex/skills/chief-wiggum
  ```
- **Generic skill-aware harness** — symlink `skills/chief-wiggum` into the harness's skill directory; it reads `SKILL.md` + `references/`.

The standalone Claude interactive delegate skill installs the same way:

```bash
ln -sfn "$CHIEF_WIGGUM_HOME"/skills/claude-interactive-delegate ~/.codex/skills/claude-interactive-delegate
python3 ~/.codex/skills/claude-interactive-delegate/scripts/claude_delegate.py start
```

See `AGENTS.md` and `docs/harnesses.md` for the portable core and adapter model.

**Important**: Run skills from your target project directory, not from chief-wiggum itself.

## Skills

### Product Level
| Skill | Purpose |
|-------|---------|
| `/design` | Product design stage: divergent rendered mockups → human choice → extracted tokens in `docs/design/` |

### Epic Level
| Skill | Purpose |
|-------|---------|
| `/plan-epic` | Group related issues into an epic with dependency graph and integration risks; `--from-debt` plans a budgeted remediation epic from `debt.json` (refactor tickets carrying `DEBT-` ids, boundary referrals, excluded-items record — `docs/remediation.md`) |
| `/architect` | Define contracts, invariants, state machines, ADRs, and integration tests for an epic |
| `/implement-wave` | Implement an epic in dependency-ordered parallel waves |
| `/close-epic` | Epic-level quality gate: integration tests, mutation testing, stitch-audit, retrospective; for remediation epics, re-runs the debt inventory and hard-checks every ticketed `DEBT-` id is gone (`plan_from_debt.py verify`) |

### Ticket Level
| Skill | Purpose |
|-------|---------|
| `/implement` | TDD implementation loop: test-first → multi-AI consultation → structured review → verify; `refactor` tickets invert TDD (characterization tests pin current behavior first), and adopted repos get scope back-pressure (declared pathsets, found≠fixed candidate filing, prevention signals) |

### Supporting
| Skill | Purpose |
|-------|---------|
| `/setup` | Verify and install all dependencies |
| `/transcribe` | Whisper transcription → structured requirements |
| `/seed` | Architecture brainstorm and issue seeding for new projects |
| `/create-issue` | Create well-structured GitHub issues |
| `/ship` | PR creation with mermaid architecture diagrams |
| `/stitch-audit` | Cross-layer data flow analysis |
| `/code-metrics` | Literature-grounded code-quality metrics: churn, complexity, code survival, duplication, process signals |
| `/docx-review` | Word formatting review before a file leaves the building: XML checks (page size, page numbers, empty template shapes, table rules, fragile fonts, placeholders, foreign properties), a rendered page-by-page look, and word-preserving fixes |
| `/status` | Live one-screen target state: footprint mode, domain scope, gate ledger, ratchet high-water, adopted patterns, debt counts |
| `/adopt` | Brownfield entry for repos CW didn't build: shape survey → footprint election → real-test-run ratchet baseline + debt baseline → grandfathering with expiry → adoption record |
| `/tutorial-video` | Narrated click-through tutorial video: script → recording → TTS narration → .mp4 + .srt |
| `/update` | Refresh AI model IDs and library versions |
| `/apply-pattern` | Install a registry pattern's contract pack into a project |
| `/saas-gate` | Check security, tenant isolation, performance and observability against a running app |
| `/ux-review` | Walk through a built product as each kind of user and report where it gets in the way |
| `/business-consultant` | Unit economics and a pricing-model recommendation |
| `/reflect` | Review how well the workflow served a finished project and draft improvement issues for this repository |
| `/keep-going` | Stop a long Claude Code session from going idle |

### Portable Skills
| Skill | Purpose |
|-------|---------|
| `$claude-interactive-delegate` | Delegate bounded agent tasks to a persistent interactive Claude Code tmux session |

## Pipeline

```mermaid
%%{init: {'theme': 'base', 'themeVariables': {'primaryColor': '#003f5c', 'primaryTextColor': '#fff', 'primaryBorderColor': '#2f4b7c', 'secondaryColor': '#665191', 'tertiaryColor': '#a05195', 'lineColor': '#2f4b7c', 'textColor': '#333'}}}%%
graph TD
    subgraph "Input"
        A["/transcribe"]:::entry
        B["/seed"]:::entry
        C["/create-issue"]:::default
        D["Requirements / Issues"]:::default
        X["Existing codebase"]:::default
        AD["/adopt<br/>(survey · elect · baseline · grandfather)"]:::entry
    end

    subgraph "Product Design"
        N["/design"]:::new
    end

    subgraph "Epic Flow"
        E["/plan-epic"]:::modified
        F["/architect"]:::new
        G["/implement<br/>(per ticket)"]:::modified
        W["/implement-wave<br/>(parallel)"]:::modified
        H["/close-epic"]:::new
    end

    A --> D
    B --> C
    B --> E
    B --> N
    N --> E
    C --> E
    E --> F
    X --> AD
    AD -->|"/architect per epic"| F
    AD -->|"debt.json → /plan-epic --from-debt<br/>(budgeted refactor tickets)"| E
    H -->|"remediation epic: inventory re-run<br/>proves ticketed DEBT- ids gone"| AD
    N -.->|"docs/design/"| F
    F --> G
    F --> W
    G --> G
    G --> H
    W --> H

    classDef entry fill:#ff7c43,stroke:#ffa600,color:#fff
    classDef default fill:#003f5c,stroke:#2f4b7c,color:#fff
    classDef modified fill:#665191,stroke:#a05195,color:#fff
    classDef new fill:#d45087,stroke:#f95d6a,color:#fff
```

## `/implement` — Orchestration Detail

```mermaid
%%{init: {'theme': 'dark'}}%%
sequenceDiagram
    participant U as User
    participant O as Orchestrator
    participant AI as Codex / Gemini / Opus
    participant S as Sonnet (worktree)

    U->>O: /implement owner/repo#42
    O->>O: Resolve paths, load epic context

    rect rgba(102, 81, 145, 0.25)
        note right of O: Step 4 — Multi-AI consultation
        par Approach gathering
            O->>AI: Codex consultation
            O->>AI: Gemini consultation
            O->>AI: Opus exploration
        end
        AI-->>O: Three approaches
        O->>AI: Opus reconciliation (+ epic contracts)
        AI-->>O: Implementation plan
    end

    O-->>U: Approach summary (checkpoint)

    rect rgba(212, 80, 135, 0.25)
        note right of O: Step 5 — Test-first specification
        O->>S: Write failing tests (TDD red phase)
        S-->>O: Tests written, all failing
    end

    rect rgba(212, 80, 135, 0.25)
        note right of O: Step 6 — Implementation
        O->>S: Make tests pass + enforce contracts
        S->>S: Code, lint, fix
        S-->>O: All tests green
    end

    rect rgba(102, 81, 145, 0.25)
        note right of O: Step 7 — Structured review
        par Review (with checklist)
            O->>AI: Codex review
            O->>AI: Gemini review
        end
        AI-->>O: Checklist scorecard + findings
    end

    O->>O: Static analysis gate
    O->>O: Apply fixes & verify independently
    O->>O: Verify contract enforcement
    O->>O: Browser-use / E2E validation
    O->>O: Create PR with mermaid diagrams
    O-->>U: PR link
```

## Architecture

```mermaid
%%{init: {'theme': 'base', 'themeVariables': {'primaryColor': '#003f5c', 'primaryTextColor': '#fff', 'primaryBorderColor': '#2f4b7c', 'secondaryColor': '#665191', 'tertiaryColor': '#a05195', 'lineColor': '#2f4b7c', 'textColor': '#333'}}}%%
graph TD
    subgraph "Chief Wiggum"
        Core["Portable workflow core<br/>skills/ + templates/ + config/"]:::entry
        ClaudeAdapter["Claude Code adapter<br/>.claude/commands/"]:::entry
        Scripts["scripts/"]:::modified
        Templates["templates/"]:::modified
    end

    subgraph "AI Backends"
        Codex["OpenAI Codex"]:::existing
        Gemini["Google Gemini"]:::existing
        Opus["Claude Opus"]:::existing
    end

    subgraph "Target Repo (worktree)"
        Code["Source code"]:::new
        Tests["Test suite"]:::new
        BU["Browser-use / E2E"]:::new
    end

    subgraph "Infrastructure"
        GH["GitHub CLI"]:::existing
        Keyring["System Keyring"]:::existing
        Whisper["Whisper"]:::existing
    end

    ClaudeAdapter --> Core
    Core --> Scripts
    Core --> Templates
    Scripts -->|consult_ai.py| Codex
    Scripts -->|consult_ai.py| Gemini
    Scripts -->|sub-agent| Opus
    Scripts -->|repo.py| GH
    Scripts -->|keychain.py| Keyring
    Scripts -->|transcribe| Whisper
    Scripts -->|implement in| Code
    Code --> Tests
    Code --> BU

    classDef entry fill:#ff7c43,stroke:#ffa600,color:#fff
    classDef existing fill:#003f5c,stroke:#2f4b7c,color:#fff
    classDef modified fill:#665191,stroke:#a05195,color:#fff
    classDef new fill:#d45087,stroke:#f95d6a,color:#fff
```

## Requirements

- **Python >= 3.11**
- `git` for the smallest run; GitHub CLI (`gh`) and Claude Code (`claude`) for the commands
- Provider CLIs for the multi-model steps: OpenAI Codex (`codex`), Google Gemini (`gemini`)
- Optional delegate support: `tmux` for `$claude-interactive-delegate`
- Optional transcription support: ffmpeg, openai-whisper
- Secrets stored in system keyring (managed via `python3 scripts/keychain.py`)

Check only the profiles you intend to use:

```bash
python3 scripts/check_deps.py --for core
python3 scripts/check_deps.py --for core --provider claude-interactive
python3 scripts/check_deps.py --for core --provider codex --provider gemini
python3 scripts/check_deps.py --for transcription
python3 scripts/check_deps.py --for browser-validation
```

## Provider Roles

AI backends are configured by role in `config/providers.json`. Workflows can still call a provider directly:

```bash
python3 scripts/consult_ai.py codex prompt.md -o response.md
```

They can also consult a role quorum:

```bash
python3 scripts/consult_ai.py --role reviewer prompt.md --output-dir ~/.chief-wiggum/tmp/reviews
```

Repository-reading calls should pass `--cwd CHECKOUT`; see [reviewer read scope](docs/reviewer-read-scope.md) for enforced boundaries, manifest scope and post-run audits.

Role config controls which providers are required or optional. Ordinary optional-provider failures or disabled optional providers do not block the quorum; required providers must be enabled and return successfully. An outside-checkout read finding fails the review even from an optional seat.

## Helper CLI (`cw`)

The portable workflow mechanics are tested Python helpers under `scripts/`. The `cw` facade lists and dispatches to them for discoverability — each command forwards its args to the matching `scripts/<helper>.py`, whose standalone entrypoint remains valid:

```bash
python3 scripts/cw.py                       # list helpers
python3 scripts/cw.py context acme/app#42   # shared workflow context
python3 scripts/cw.py plan-waves --edges '{"1": [], "2": [1]}'
python3 scripts/cw.py run-verification --repo . --profile test,lint --dry-run
```
