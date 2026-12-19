"""Project verification runner (P1-9).

`/implement`, `/implement-wave`, `/ship`, and `/close-epic` all repeat heuristics
for detecting how to test/lint/build/smoke a target repo (Go, Node, Python,
.NET, Docker, Playwright, Makefile). This turns that into a tested detector + command
planner that emits structured evidence (command, cwd, exit code, duration, log
tail) instead of terminal prose.

Verification walks source layers recursively, pruning dependencies, generated
outputs, fixtures, nested checkouts and directory symlinks. Each layer reports requested profiles
it ran or skipped; a skipped profile prevents an overall successful verdict.
Python tooling uses the nearest .venv within the repository when available.

Detection and command *planning* are pure and unit-testable without executing
any build tool. Execution is a thin, injectable layer.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from pathlib import Path

PROFILES = ("test", "lint", "build", "smoke")

# Repo-relative junit-xml report path a pytest-based "test" step is expected
# to write (chief-wiggum#284): `/implement` Step 8 runs the suite via this
# runner, then Step 8b's `ratchet.py score` re-ran the SAME suite from
# scratch just to hash the pass-set — paying for it twice. `verify()` sets
# PYTEST_ADDOPTS so pytest writes its results here regardless of whether it
# was invoked directly (LANG_COMMANDS) or via a Makefile target that happens
# to shell out to pytest (this repo's own `make test`); `ratchet.py score
# --reuse-report` (see ratchet.py) then parses it instead of re-running.
PYTEST_JUNIT_REPORT = ".cw-verify-pytest.xml"

# Per-language command for each non-smoke profile.
LANG_COMMANDS: dict[str, dict[str, list[str]]] = {
    "go": {
        "test": ["go", "test", "./..."],
        "lint": ["go", "vet", "./..."],
        "build": ["go", "build", "./..."],
    },
    "node": {
        "test": ["npm", "test"],
        "lint": ["npm", "run", "lint"],
        "build": ["npm", "run", "build"],
    },
    "python": {
        "test": ["python3", "-m", "pytest"],
        "lint": ["python3", "-m", "ruff", "check", "."],
        "build": ["python3", "-m", "build"],
    },
    # .NET (#259). `dotnet test` builds first, so a build step is not implied
    # by the test step; `dotnet format --verify-no-changes` is the analyzer/
    # style check that exits non-zero on findings without rewriting the tree.
    "dotnet": {
        "test": ["dotnet", "test"],
        "lint": ["dotnet", "format", "--verify-no-changes"],
        "build": ["dotnet", "build"],
    },
}

# .NET solution/project manifests. `.sln`/`.slnx` and `Directory.Build.props`
# live at the root; `.csproj` (and F#/VB siblings) sit one directory per
# project down, so the probe walks a bounded depth rather than the whole tree.
_DOTNET_SOLUTION_GLOBS = ("*.sln", "*.slnx")
_DOTNET_ROOT_GLOBS = _DOTNET_SOLUTION_GLOBS + ("Directory.Build.props", "Directory.Packages.props")
_DOTNET_PROJECT_SUFFIXES = (".csproj", ".fsproj", ".vbproj")
_DOTNET_PROBE_DEPTH = 3
_DOTNET_SKIP_DIRS = {
    ".git", "node_modules", "bin", "obj", "packages", "dist", "build", "out",
    ".vs", ".venv", "venv", "vendor", "artifacts", "TestResults",
}


def _dotnet_solutions(root: Path) -> tuple[str, ...]:
    """Root-level solution filenames, sorted. Named explicitly because a bare
    `dotnet test` in a directory holding MORE THAN ONE solution fails with
    MSB1011 — and a real .NET monolith commonly ships several (the #259 target
    has 8), so "just run dotnet test" would never have run at all there."""
    return tuple(sorted(
        p.name for pattern in _DOTNET_SOLUTION_GLOBS for p in root.glob(pattern) if p.is_file()
    ))


def _dotnet_projects(root: Path, max_depth: int = _DOTNET_PROBE_DEPTH) -> tuple[str, ...]:
    """Project files under ``root``, repo-relative and sorted. Bounded walk: a
    big monolith must not cost a full-tree scan, and a stray ``.csproj`` inside
    ``node_modules``/``bin`` must not count."""
    found: list[str] = []
    frontier = [(root, 0)]
    while frontier:
        current, depth = frontier.pop()
        try:
            entries = list(current.iterdir())
        except OSError:
            continue
        for entry in entries:
            if entry.is_file() and entry.suffix in _DOTNET_PROJECT_SUFFIXES:
                found.append(entry.relative_to(root).as_posix())
            elif entry.is_dir() and depth < max_depth and _is_source_directory(entry):
                frontier.append((entry, depth + 1))
    return tuple(sorted(found))


# `Foo.Tests.csproj` / `FooTest.csproj` — the near-universal .NET test-project
# convention. Case-SENSITIVE camel-case `Test`, so `Manifest.csproj` is not one.
_DOTNET_TEST_PROJECT_RE = re.compile(r"(^|/|[A-Za-z0-9_.])Tests?\.(cs|fs|vb)proj$")


def _find_dotnet(root: Path, max_depth: int = _DOTNET_PROBE_DEPTH) -> bool:
    """True when ``root`` looks like a .NET tree."""
    if any(next(root.glob(pattern), None) is not None for pattern in _DOTNET_ROOT_GLOBS):
        return True
    return bool(_dotnet_projects(root, max_depth))


def dotnet_test_targets(solutions: Iterable[str], projects: Iterable[str]) -> tuple[str, ...]:
    """What `dotnet test` should be pointed at — and NEVER a target that
    cannot run (#259 review).

    `dotnet test` does not discover projects recursively: in a repo whose
    projects live under `src/` with no root solution, a bare `dotnet test`
    fails with MSB1003 and writes no results at all. And a non-test project
    exits 0 while writing no results, so "just run every project" turns one
    library into a hard suite failure.

    Order of preference: root solutions; else test-named projects; else a lone
    project. Otherwise NOTHING — no runnable test target could be identified,
    which the caller must surface as an unmeasured gap rather than paper over
    with a command that is known to fail.
    """
    solutions, projects = list(solutions), list(projects)
    if solutions:
        return tuple(solutions)
    test_projects = [p for p in projects if _DOTNET_TEST_PROJECT_RE.search(p)]
    if test_projects:
        return tuple(test_projects)
    return tuple(projects) if len(projects) == 1 else ()


def dotnet_commands(profile: str, solutions: Iterable[str],
                    projects: Iterable[str] = ()) -> list[list[str]]:
    """`dotnet <profile>` commands for a detection, one per resolved target.

    `build`/`lint` operate on everything (a solution, or every project); only
    `test` narrows to runnable test targets.
    """
    base = LANG_COMMANDS["dotnet"][profile]
    solutions, projects = list(solutions), list(projects)
    if profile == "test":
        targets: tuple[str, ...] = dotnet_test_targets(solutions, projects)
    else:
        targets = tuple(solutions) or tuple(projects)
    if not targets:
        return []
    return [base + [t] for t in targets]


# Match a make rule line (target[s] before ':'), excluding ':=' assignments.
# The captured group may hold several space-separated targets (grouped rule).
_MAKE_TARGET_LINE = re.compile(r"^([A-Za-z0-9_.\-/ ]+?):(?!=)")
_MAKEFILE_NAMES = ("Makefile", "makefile", "GNUmakefile")

# These contain installed/generated code or test inputs, not source layers.
# Prune before descending: dependencies can contain thousands of manifests.
_LAYER_SKIP_DIRS = (_DOTNET_SKIP_DIRS - {"packages"}) | {
    "__pycache__", ".tox", ".nox", ".cache", ".pytest_cache", ".mypy_cache",
    ".ruff_cache", ".next", ".nuxt", ".output", ".svelte-kit", "coverage",
    "fixtures", "__fixtures__", "testdata", "test_data",
}
_LAYER_MANIFESTS = {
    *_MAKEFILE_NAMES, "go.mod", "pyproject.toml", "setup.py", "package.json",
    "Directory.Build.props", "Directory.Packages.props",
    "docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml",
    "playwright.config.ts", "playwright.config.js", "playwright.config.mjs",
}


def _is_source_directory(path: Path) -> bool:
    """Keep both discovery walks inside the target checkout's source tree."""
    return (
        path.name not in _LAYER_SKIP_DIRS
        and not path.is_symlink()
        and not (path / ".git").exists()
        # Worker state can remain here even without its checkout's .git marker.
        and not (path.name == "worktrees" and path.parent.name == ".claude")
    )


def _parse_make_targets(text: str) -> set[str]:
    targets: set[str] = set()
    for line in text.splitlines():
        match = _MAKE_TARGET_LINE.match(line)
        if not match:
            continue
        for name in match.group(1).split():
            if not name.startswith("."):  # skip .PHONY etc.
                targets.add(name)
    return targets

Runner = Callable[[list[str], str], tuple[int, str]]
Clock = Callable[[], float]


@dataclass
class Detection:
    has_makefile: bool = False
    make_targets: tuple[str, ...] = ()
    has_go: bool = False
    has_python: bool = False
    has_dotnet: bool = False
    dotnet_solutions: tuple[str, ...] = ()
    dotnet_projects: tuple[str, ...] = ()
    has_node: bool = False
    node_scripts: tuple[str, ...] = ()
    has_docker_compose: bool = False
    has_playwright: bool = False

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class PlannedStep:
    profile: str
    tool: str
    command: list[str]
    cwd: str
    # Layer-relative junit-xml path this step is expected to WRITE, when the
    # tool is plausibly pytest (#284) — None for every other case (unchanged
    # behavior: go/node/dotnet/smoke steps never set this).
    report: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class StepEvidence:
    profile: str
    tool: str
    command: list[str]
    cwd: str
    exit_code: int | None = None
    duration_s: float | None = None
    log_tail: str = ""
    ok: bool = False
    planned_only: bool = False
    report: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class LayerEvidence:
    path: str
    cwd: str
    detection: Detection
    skipped_profiles: dict[str, str] = field(default_factory=dict)
    steps: list[StepEvidence] = field(default_factory=list)

    @property
    def status(self) -> str:
        if any(not s.ok and not s.planned_only for s in self.steps):
            return "failed"
        if not self.steps:
            return "skipped"
        if self.skipped_profiles:
            return "incomplete"
        return "planned" if all(s.planned_only for s in self.steps) else "passed"

    def to_dict(self) -> dict:
        return {**asdict(self), "status": self.status}


@dataclass
class VerificationReport:
    repo: str
    profiles: list[str]
    detection: Detection
    steps: list[StepEvidence] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    layers: list[LayerEvidence] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        # Zero steps is NOT success: "nothing verified" must not green-light a
        # ship. A run is ok only if it executed (or planned) at least one step
        # and none failed.
        return (
            bool(self.steps)
            and all(s.ok or s.planned_only for s in self.steps)
            and all(layer.status in {"passed", "planned"} for layer in self.layers)
            and not self.warnings
        )

    def to_dict(self) -> dict:
        return {
            "repo": self.repo,
            "profiles": self.profiles,
            "detection": self.detection.to_dict(),
            "ok": self.ok,
            "steps": [s.to_dict() for s in self.steps],
            "layers": [layer.to_dict() for layer in self.layers],
            "warnings": self.warnings,
        }

    def render_markdown(self) -> str:
        lines = ["# Verification Report", "", f"Repo: `{self.repo}`", f"Profiles: {', '.join(self.profiles)}", ""]
        for layer in self.layers:
            lines.append(f"- Layer `{layer.path}`: {layer.status}")
            for profile, reason in layer.skipped_profiles.items():
                lines.append(f"  - {profile}: skipped — {reason}")
        if self.layers:
            lines.append("")
        if not self.steps:
            lines.append("_No verification steps planned (nothing detected)._")
        for s in self.steps:
            cmd = " ".join(s.command)
            if s.planned_only:
                lines.append(f"- [plan] `{cmd}` (cwd `{s.cwd}`)")
            else:
                mark = "✓" if s.ok else "✗"
                dur = f"{s.duration_s:.1f}s" if s.duration_s is not None else "?"
                lines.append(f"- {mark} `{cmd}` (cwd `{s.cwd}`) — exit {s.exit_code} in {dur}")
                if not s.ok and s.log_tail:
                    lines.append("  ```")
                    lines += [f"  {ln}" for ln in s.log_tail.splitlines()[-15:]]
                    lines.append("  ```")
        if self.warnings:
            lines += ["", "## Warnings", ""] + [f"- {w}" for w in self.warnings]
        return "\n".join(lines) + "\n"


def detect_project(repo: str | Path) -> Detection:
    """Detect build tooling present in ``repo`` (pure filesystem inspection)."""
    root = Path(repo)
    det = Detection()

    makefile = next((root / n for n in _MAKEFILE_NAMES if (root / n).is_file()), None)
    if makefile is not None:
        det.has_makefile = True
        try:
            det.make_targets = tuple(sorted(_parse_make_targets(makefile.read_text())))
        except OSError:
            det.make_targets = ()

    det.has_go = (root / "go.mod").is_file()
    det.has_python = (root / "pyproject.toml").is_file() or (root / "setup.py").is_file()
    det.dotnet_solutions = _dotnet_solutions(root)
    det.dotnet_projects = _dotnet_projects(root)
    det.has_dotnet = bool(det.dotnet_solutions or det.dotnet_projects) or any(
        (root / name).is_file() for name in ("Directory.Build.props", "Directory.Packages.props")
    )

    pkg = root / "package.json"
    if pkg.is_file():
        det.has_node = True
        try:
            package = json.loads(pkg.read_text())
            scripts = package.get("scripts", {}) if isinstance(package, dict) else {}
            det.node_scripts = tuple(sorted(
                name for name, command in scripts.items()
                if isinstance(command, str) and command.strip()
            )) if isinstance(scripts, dict) else ()
        except (json.JSONDecodeError, OSError):
            det.node_scripts = ()

    det.has_docker_compose = any(
        (root / name).is_file()
        for name in ("docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml")
    )
    det.has_playwright = any(
        (root / name).is_file()
        for name in ("playwright.config.ts", "playwright.config.js", "playwright.config.mjs")
    )
    return det


def _has_tooling(detection: Detection) -> bool:
    return any((detection.has_makefile, detection.has_go, detection.has_python,
                detection.has_node, detection.has_dotnet, detection.has_docker_compose,
                detection.has_playwright))


def discover_layers(repo: str | Path) -> list[tuple[Path, Detection]]:
    """Find source manifests recursively, without following directory symlinks.

    Keep existing .NET aggregate planning: projects already owned by a parent
    detection/solution must not run a second time as independent layers.
    """
    root = Path(repo).absolute()
    layers: list[tuple[Path, Detection]] = []
    covered_projects: set[Path] = set()
    solution_roots: list[Path] = []

    def walk_error(error: OSError) -> None:
        raise error

    for current, directories, files in os.walk(root, onerror=walk_error):
        current = Path(current)
        directories[:] = sorted(
            name for name in directories
            if _is_source_directory(current / name)
        )
        if current != root and not (
            _LAYER_MANIFESTS.intersection(files)
            or any(Path(name).suffix in (*_DOTNET_PROJECT_SUFFIXES, ".sln", ".slnx")
                   for name in files)
        ):
            continue
        detection = detect_project(current)
        if any(current.is_relative_to(owner) for owner in solution_roots):
            detection.has_dotnet = False
            detection.dotnet_solutions = ()
            detection.dotnet_projects = ()
        elif detection.has_dotnet:
            detection.dotnet_projects = tuple(
                project for project in detection.dotnet_projects
                if current / project not in covered_projects
            )
            if detection.dotnet_solutions:
                solution_roots.append(current)
            elif not detection.dotnet_projects and not any(
                name in files for name in ("Directory.Build.props", "Directory.Packages.props")
            ):
                detection.has_dotnet = False
            covered_projects.update(current / p for p in detection.dotnet_projects)
        if _has_tooling(detection):
            layers.append((current, detection))
    return layers


def _project_python(layer: Path, repo: Path) -> Path | None:
    """Nearest .venv up to the repo root; keep the venv's symlink identity."""
    for directory in (layer, *layer.parents):
        for relative in (".venv/bin/python", ".venv/bin/python3", ".venv/Scripts/python.exe"):
            candidate = directory / relative
            if candidate.is_file() or candidate.is_symlink():
                return candidate
        if directory == repo:
            break
    return None


def plan_steps(repo: str | Path, profiles: Iterable[str], detection: Detection,
               *, repository_root: str | Path | None = None) -> list[PlannedStep]:
    """Plan verification commands for ``profiles`` given a detection (pure)."""
    root = str(repo)
    python = _project_python(Path(repo).absolute(), Path(repository_root or repo).absolute())
    steps: list[PlannedStep] = []

    for profile in profiles:
        if profile == "smoke":
            if detection.has_docker_compose:
                # --wait blocks until services are healthy/running and fails if
                # they don't come up, so this is a bounded readiness check.
                steps.append(
                    PlannedStep("smoke", "docker-compose", ["docker", "compose", "up", "-d", "--wait"], root)
                )
            if detection.has_playwright:
                # --no-install runs only a locally-installed Playwright (never
                # fetches an unpinned package over the network).
                steps.append(
                    PlannedStep("smoke", "playwright", ["npx", "--no-install", "playwright", "test"], root)
                )
            continue

        # A "test"-profile step that's plausibly pytest gets the junit report
        # path attached (#284) — whether reached via LANG_COMMANDS directly,
        # or via a Makefile target on a repo that also has_python (this
        # repo's own `make test` is a bare pytest underneath; a Makefile
        # target is opaque text, so has_python is the best available signal).
        pytest_report = PYTEST_JUNIT_REPORT if (profile == "test" and detection.has_python) else None

        # Prefer a Makefile target named exactly for the profile.
        if detection.has_makefile and profile in detection.make_targets:
            steps.append(PlannedStep(profile, "make", ["make", profile], root, report=pytest_report))
            continue

        if detection.has_go:
            steps.append(PlannedStep(profile, "go", LANG_COMMANDS["go"][profile], root))
        if detection.has_python:
            command = list(LANG_COMMANDS["python"][profile])
            if python is not None:
                command[0] = str(python)
            steps.append(
                PlannedStep(profile, "python", command, root,
                            report=pytest_report)
            )
        if detection.has_node and profile in detection.node_scripts:
            steps.append(PlannedStep(profile, "node", LANG_COMMANDS["node"][profile], root))
        if detection.has_dotnet:
            steps += [
                PlannedStep(profile, "dotnet", cmd, root)
                for cmd in dotnet_commands(
                    profile, detection.dotnet_solutions, detection.dotnet_projects)
            ]

    return steps


def _default_runner(command: list[str], cwd: str, env: dict[str, str] | None = None) -> tuple[int, str]:
    result = subprocess.run(
        command, cwd=cwd, capture_output=True, text=True, timeout=1800, env=env
    )
    return result.returncode, (result.stdout or "") + (result.stderr or "")


def _call_runner(
    runner: Runner, command: list[str], cwd: str, env: dict[str, str] | None
) -> tuple[int, str]:
    """Call ``runner`` with an ``env`` override when one applies, falling back
    to the original 2-arg call when the runner doesn't accept it (#284:
    ``Runner`` predates the ``env`` kwarg — every existing custom runner, in
    this codebase and any caller's, is a 2-arg callable and must keep working
    unchanged; the kwarg is purely additive)."""
    if env is not None:
        try:
            return runner(command, cwd, env=env)
        except TypeError:
            pass
    return runner(command, cwd)


def _log_tail(output: str, lines: int = 50) -> str:
    if lines <= 0:
        return ""
    return "\n".join(output.splitlines()[-lines:])


def verify(
    repo: str | Path,
    profiles: Iterable[str] = ("test",),
    *,
    dry_run: bool = False,
    runner: Runner = _default_runner,
    clock: Clock | None = None,
    log_tail_lines: int = 50,
) -> VerificationReport:
    """Detect, plan, and (unless ``dry_run``) execute verification steps."""
    # Dedupe while preserving order so --profile test,test runs each step once.
    profiles = list(dict.fromkeys(profiles))
    detection = detect_project(repo)
    report = VerificationReport(repo=str(repo), profiles=profiles, detection=detection)

    root = Path(repo).absolute()
    planned: list[tuple[PlannedStep, LayerEvidence]] = []
    try:
        layers = discover_layers(root)
    except OSError as exc:
        report.warnings.append(f"layer discovery incomplete: {exc}")
        layers = []
    for directory, layer_detection in layers:
        layer_steps = plan_steps(directory, profiles, layer_detection, repository_root=root)
        layer = LayerEvidence(directory.relative_to(root).as_posix(), str(directory), layer_detection)
        for profile in profiles:
            if not any(step.profile == profile for step in layer_steps):
                reason = "no runnable command detected for this profile"
                layer.skipped_profiles[profile] = reason
                report.warnings.append(f"layer {layer.path}: {profile} skipped — {reason}")
        report.layers.append(layer)
        planned.extend((step, layer) for step in layer_steps)
    if not planned:
        report.warnings.append("no verification steps detected for the requested profiles")

    if dry_run:
        for step, layer in planned:
            evidence = StepEvidence(step.profile, step.tool, step.command, step.cwd,
                                    planned_only=True, report=step.report)
            report.steps.append(evidence)
            layer.steps.append(evidence)
        return report

    import time

    now = clock or time.monotonic
    for step, layer in planned:
        env_override: dict[str, str] | None = None
        python = _project_python(Path(step.cwd), root)
        if python is not None:
            # Also pin Python/pytest invoked indirectly by Make/npm scripts.
            env_override = dict(os.environ)
            env_override["PATH"] = str(python.parent) + os.pathsep + os.environ.get("PATH", "")
            env_override["VIRTUAL_ENV"] = str(python.parent.parent)
        if step.report:
            # Pre-clear (#284, mirrors the trx pre-run clearing in
            # ratchet.py's run_suite): a stale report surviving from an
            # earlier, unrelated run must never be silently read as this
            # run's result if the runner fails to (re)write it.
            report_path = Path(step.cwd) / step.report
            try:
                report_path.unlink()
            except OSError:
                pass
            existing_addopts = os.environ.get("PYTEST_ADDOPTS", "")
            junit_opt = shlex.quote(f"--junit-xml={report_path}")
            if env_override is None:
                env_override = dict(os.environ)
            env_override["PYTEST_ADDOPTS"] = f"{existing_addopts} {junit_opt}".strip()

        start = now()
        try:
            exit_code, output = _call_runner(runner, step.command, step.cwd, env_override)
        except Exception as exc:  # noqa: BLE001 - a missing tool shouldn't abort the run
            evidence = StepEvidence(
                step.profile, step.tool, step.command, step.cwd,
                exit_code=None, duration_s=round(now() - start, 3),
                log_tail=f"runner error: {exc}", ok=False, report=step.report,
            )
        else:
            evidence = StepEvidence(
                step.profile, step.tool, step.command, step.cwd,
                exit_code=exit_code, duration_s=round(now() - start, 3),
                log_tail=_log_tail(output, log_tail_lines), ok=(exit_code == 0),
                report=step.report,
            )
        report.steps.append(evidence)
        layer.steps.append(evidence)
    return report
