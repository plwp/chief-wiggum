# Taste browser review

[Taste Skill](https://www.tasteskill.dev) supplies two complementary browser
checkers: layout/containment (`consistency.mjs`) and page weight/render budgets
(`perf.mjs`). CW runs both on each selected public page at **1440, 768 and 390px**.
FAIL blocks implementation and release; WARN is included in the review findings.
A missing checker, bad pin, browser error or incomplete measurement also blocks.
UX review still finishes its report, with an unsuccessful verdict when blocked.

This supplements the [performance gate](perf-gate.md), its cold production-shaped
walk, the signed-in journey walk and the visual design review. Keep those steps:
these tools load public pages and cannot establish signed-in task behaviour or API
latency. Taste's CPU timing results are laboratory measurements; its busy-host
warnings must stay visible.

## Inputs and invocation

The workflow writes a JSON array of live public URLs to its temporary review
directory, for example `["http://127.0.0.1:3000/", "http://127.0.0.1:3000/about"]`.
Build that inventory from the target's route map and the changed files, including
pages affected by shared layouts, navigation, styles and assets. Record the base
ref and each page's source/change reason alongside it as `public-pages-scope.md`.
Do not guess a URL from a source filename. Use the running seeded local build
where possible. A missing or unknown inventory blocks; `[]` is only valid after
establishing there are no affected public pages and recording why.

- UX review and the implement visual step select **each changed public page**.
  A whole-product UX review with no change range selects all public pages.
- The **release node**, represented by `/ship` Step 3b in this repository's
  workflow adapter, selects **every public page**, including unchanged pages.
  This checkout has no separate `nodes/release.yaml` or node executor.
- Confirm each selected URL loads the intended public page before running.
  Do not pass credentials or signed-in URLs. Keep browser output, screenshots and
  manifests in the workflow's temporary directory; they are review artifacts, not
  material to commit automatically into a public repository.

```bash
"${CW_PY:-python3}" "$CW_HOME/scripts/check_taste.py" \
  --pages "$REVIEW_TMP/public-pages.json" --output-dir "$REVIEW_TMP/taste"
```

Resolve `CW_HOME` with `scripts/env.py` and the target with `scripts/repo.py`, as
in the calling workflow. `--vendor-dir` overrides the clone location, but never
the required pin. There is no auto-install or auto-update during review.

The runner saves `summary.json` and `summary.md`, plus per-page, per-checker raw
JSON, stdout/stderr logs, commands, measured widths, finding details and consistency
crops in a fresh `run-*` directory. It runs all selected pages even after a FAIL.
Exit 0 means pass (possibly with WARN) or explicitly inapplicable; exit 1 means
FAIL or measurement error. Feed the summary and raw reports into the review and
PR/release evidence. Triage false positives explicitly and re-run after fixes;
never silently treat a failed or unmeasured page as passed.

## Reviewed pin and prerequisites

Upstream: <https://github.com/Leonxlnx/taste-skill> (MIT).
Reviewed commit: **`9b4bf937a1f69348126959c15d2f99a73e65699b`** (`9b4bf93`).
The scripts live under `skills/taste-skill/scripts/` in that clone.
Default location: `~/.chief-wiggum/vendor/taste-skill`.

Requires **Node 22+** and Chrome/Chromium/Edge. Set `CHROME_PATH` if the browser is
outside the checkers' standard locations. Each invocation uses a separate private
browser profile. No npm packages or install scripts are required.

To provision the reviewed clone deliberately:

```bash
mkdir -p "$HOME/.chief-wiggum/vendor"
git clone https://github.com/Leonxlnx/taste-skill.git "$HOME/.chief-wiggum/vendor/taste-skill"
git -C "$HOME/.chief-wiggum/vendor/taste-skill" checkout --detach 9b4bf937a1f69348126959c15d2f99a73e65699b
```

To update: fetch a candidate commit, **read its diff** (including scripts, imports,
budgets, browser launch, network and filesystem behaviour), then deliberately
change `PIN` in `scripts/check_taste.py` and this documentation in one reviewed PR.
Re-run the planted-page trial and the affected tests before adopting it. Do not
follow the upstream branch tip during a review.

## Reproduce the browser trial

```bash
CW_TASTE_TEST_VENDOR="$HOME/.chief-wiggum/vendor/taste-skill" \
  "${CW_PY:-python3}" -m pytest tests/test_check_taste.py::test_planted_page_fails_real_pinned_checkers -q
```

The trial serves a generated page on loopback with a button past the viewport and
a valid 3 MiB eager PNG. It requires both real pinned checkers to report FAIL at
all three widths, specifically an overflow/layout failure and an image budget
failure. Without `CW_TASTE_TEST_VENDOR` that trial is explicitly skipped; ordinary
unit checks exercise orchestration and reporting with controlled checker results.
