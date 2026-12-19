"""Verification covers each source layer and uses its project environment."""

from __future__ import annotations

import json
import subprocess
import sys
import venv
from pathlib import Path

import pytest
from chief_wiggum import verification as v


def _node(root, scripts):
    root.mkdir(parents=True, exist_ok=True)
    (root / "package.json").write_text(json.dumps({"scripts": scripts}))


def _python(root):
    root.mkdir(parents=True, exist_ok=True)
    (root / "pyproject.toml").write_text("[project]\nname='sample'\n")


def _tooling_venv(root):
    """Real isolated interpreter, with tiny local stand-ins for tool entrypoints."""
    env = root / ".venv"
    venv.EnvBuilder(with_pip=False).create(env)
    # Modules in the target directory need no downloads or ambient packages.
    for module in ("pytest", "ruff", "build"):
        (root / f"{module}.py").write_text(
            "import json, sys\nfrom pathlib import Path\n"
            "with Path('runs.jsonl').open('a') as out:\n"
            "    out.write(json.dumps({'prefix': sys.prefix, 'cwd': str(Path.cwd()), "
            "'tool': Path(__file__).stem}) + '\\n')\n"
        )
    return env


def test_root_make_does_not_hide_failing_nested_layer(tmp_path):
    (tmp_path / "Makefile").write_text("test lint build:\n\t@true\n")
    web = tmp_path / "apps" / "web"
    _node(web, dict.fromkeys(("test", "lint", "build"), "tool"))
    calls = []

    def runner(cmd, cwd):
        calls.append((cmd, Path(cwd)))
        return (9, "web tests failed") if cmd == ["npm", "test"] else (0, "ok")

    report = v.verify(tmp_path, ["test", "lint", "build"], runner=runner)
    assert report.ok is False
    assert calls == [
        (["make", "test"], tmp_path), (["make", "lint"], tmp_path),
        (["make", "build"], tmp_path), (["npm", "test"], web),
        (["npm", "run", "lint"], web), (["npm", "run", "build"], web),
    ]
    layers = {layer["path"]: layer for layer in report.to_dict()["layers"]}
    assert layers["."]["status"] == "passed"
    assert layers["apps/web"]["status"] == "failed"
    assert "apps/web" in report.render_markdown()


def test_cli_executes_nested_npm_profiles_and_returns_failure(tmp_path):
    web = tmp_path / "web"
    _node(web, {
        profile: 'node -e "require(\'fs\').writeFileSync(\'' + profile +
        '.ran\', process.cwd()); process.exit(' + ("7" if profile == "test" else "0") + ')"'
        for profile in ("test", "lint", "build")
    })
    cli = Path(__file__).resolve().parents[1] / "scripts" / "run_verification.py"
    result = subprocess.run(
        [sys.executable, str(cli), "--repo", str(tmp_path), "--profile", "test,lint,build"],
        capture_output=True, text=True,
    )
    assert result.returncode == 1, result.stderr
    assert all((web / f"{profile}.ran").read_text() == str(web)
               for profile in ("test", "lint", "build"))
    data = json.loads(result.stdout)
    assert data["ok"] is False
    assert [(layer["path"], layer["status"]) for layer in data["layers"]] == [("web", "failed")]


def test_nested_layer_without_requested_script_is_visible_and_not_ok(tmp_path):
    (tmp_path / "go.mod").write_text("module sample\n")
    _node(tmp_path / "web", {"build": "tool"})
    report = v.verify(tmp_path, ["test"], runner=lambda c, w: (0, "ok"))
    assert report.ok is False
    layer = next(layer for layer in report.to_dict()["layers"] if layer["path"] == "web")
    assert layer["status"] == "skipped"
    assert "test" in layer["skipped_profiles"]
    assert layer["skipped_profiles"]["test"]
    assert "web" in report.render_markdown() and "skipped" in report.render_markdown()
    assert any("web" in warning for warning in report.warnings)


def test_partial_layer_and_dry_run_do_not_hide_missing_profile(tmp_path):
    _node(tmp_path, {"test": "tool"})
    report = v.verify(tmp_path, ["test", "build"], dry_run=True)
    assert report.ok is False
    assert [s.command for s in report.steps] == [["npm", "test"]]
    layer = report.to_dict()["layers"][0]
    assert layer["status"] == "incomplete"
    assert "build" in layer["skipped_profiles"]


@pytest.mark.parametrize("manifest", ["{bad", "[]", "null", '{"scripts": "test"}'])
def test_invalid_nested_manifest_is_reported_instead_of_ignored(tmp_path, manifest):
    (tmp_path / "go.mod").write_text("module sample\n")
    web = tmp_path / "web"
    web.mkdir()
    (web / "package.json").write_text(manifest)
    report = v.verify(tmp_path, ["test"], runner=lambda c, w: (0, "ok"))
    assert report.ok is False
    layer = next(layer for layer in report.to_dict()["layers"] if layer["path"] == "web")
    assert layer["status"] == "skipped"
    assert layer["skipped_profiles"]["test"]


@pytest.mark.parametrize("mode", ["direct", "make", "inherit", "override"])
def test_python_tools_run_in_project_venv(tmp_path, mode):
    project = tmp_path / "project with spaces"
    _python(project)
    root_env = _tooling_venv(project)
    layer = project
    expected_env = root_env
    if mode in ("inherit", "override"):
        layer = project / "services" / "api"
        _python(layer)
        for module in ("pytest", "ruff", "build"):
            (layer / f"{module}.py").write_text((project / f"{module}.py").read_text())
        if mode == "override":
            expected_env = _tooling_venv(layer)
    if mode == "make":
        (layer / "Makefile").write_text(
            "test:\n\tpython3 -m pytest\nlint:\n\tpython3 -m ruff check .\n"
            "build:\n\tpython3 -m build\n"
        )
    report = v.verify(project, ["test", "lint", "build"])
    assert report.ok, report.to_dict()
    runs = [json.loads(line) for line in (layer / "runs.jsonl").read_text().splitlines()]
    assert [run["tool"] for run in runs] == ["pytest", "ruff", "build"]
    assert {run["prefix"] for run in runs} == {str(expected_env)}
    assert {run["cwd"] for run in runs} == {str(layer)}
    if mode != "make":
        assert all(s.command[0] == str(expected_env / "bin" / "python")
                   for s in report.steps if Path(s.cwd) == layer)


def test_discovery_prunes_dependencies_outputs_fixtures_and_symlinks(tmp_path):
    _node(tmp_path / "apps" / "web", {"test": "tool"})
    excluded = ["node_modules/pkg", ".venv/lib/pkg", "vendor/pkg", "dist/app", "build/app",
                "tests/fixtures/sample", "testdata/sample", ".git/worktrees/sample", "obj/pkg",
                "__pycache__/sample", ".tox/sample", ".next/sample"]
    for directory in excluded:
        _node(tmp_path / directory, {"test": "poison"})
    (tmp_path / "linked").symlink_to(tmp_path / "apps", target_is_directory=True)
    calls = []
    report = v.verify(tmp_path, ["test"], runner=lambda c, w: calls.append((c, w)) or (0, "ok"))
    assert calls == [(["npm", "test"], str(tmp_path / "apps" / "web"))]
    assert report.ok
    assert [layer["path"] for layer in report.to_dict()["layers"]] == ["apps/web"]


@pytest.mark.parametrize("manifest", ["node", "dotnet"])
@pytest.mark.parametrize("checkout,marker", [
    pytest.param(".claude/worktrees/agent-1", None, id="worker-state"),
    pytest.param("workers/agent-1", "file", id="git-worktree"),
    pytest.param("workers/agent-1", "directory", id="nested-repository"),
])
def test_verification_excludes_nested_checkouts(tmp_path, checkout, marker, manifest):
    (tmp_path / "go.mod").write_text("module sample\n")
    # The target itself may be either a checkout or a linked worktree.
    if marker == "file":
        (tmp_path / ".git").write_text("gitdir: /unused/main\n")
    else:
        (tmp_path / ".git").mkdir()
    worker = tmp_path / checkout
    worker.mkdir(parents=True)
    if marker == "file":
        (worker / ".git").write_text("gitdir: /unused/worker\n")
    elif marker == "directory":
        (worker / ".git").mkdir()
    if manifest == "node":
        _node(worker / "web", {"test": "exit 3"})
    else:
        (worker / "Worker.Tests.csproj").write_text("<Project />\n")
    # A normal source directory with this name must still be verified.
    source = tmp_path / "worktrees" / "web"
    _node(source, {"test": "tool"})
    calls = []
    expected = [(["go", "test", "./..."], str(tmp_path)),
                (["npm", "test"], str(source))]

    def runner(command, cwd):
        calls.append((command, cwd))
        return (0, "ok") if (command, cwd) in expected else (3, "worker must not run")

    report = v.verify(tmp_path, ["test"], runner=runner)
    assert calls == expected
    assert report.ok, report.to_dict()
    assert [layer.path for layer in report.layers] == [".", "worktrees/web"]


def test_nested_go_python_and_smoke_layers_are_planned(tmp_path):
    go = tmp_path / "services" / "go"
    go.mkdir(parents=True)
    (go / "go.mod").write_text("module sample\n")
    _python(tmp_path / "services" / "python")
    web = tmp_path / "web"
    web.mkdir()
    (web / "playwright.config.ts").write_text("export default {}\n")
    (web / "compose.yaml").write_text("services: {}\n")
    report = v.verify(tmp_path, ["test", "smoke"], dry_run=True)
    assert report.ok is False
    assert {(Path(s.cwd).relative_to(tmp_path).as_posix(), s.tool) for s in report.steps} == {
        ("services/go", "go"), ("services/python", "python"),
        ("web", "docker-compose"), ("web", "playwright"),
    }
    assert {layer["path"] for layer in report.to_dict()["layers"]} == {
        "services/go", "services/python", "web",
    }


def test_dotnet_aggregate_is_not_repeated_for_child_projects(tmp_path):
    (tmp_path / "App.sln").write_text("solution\n")
    for relative in ("src/App.Tests", "src/group/component/Deep.Tests"):
        project = tmp_path / relative
        project.mkdir(parents=True)
        (project / f"{project.name}.csproj").write_text("<Project />\n")
    _node(tmp_path / "web", {"test": "tool"})
    report = v.verify(tmp_path, ["test"], dry_run=True)
    assert [s.command for s in report.steps] == [
        ["dotnet", "test", "App.sln"], ["npm", "test"],
    ]
    assert [layer["path"] for layer in report.to_dict()["layers"]] == [".", "web"]


def test_workspace_packages_are_verified(tmp_path):
    _node(tmp_path / "packages" / "ui", {"test": "tool"})
    calls = []
    report = v.verify(tmp_path, ["test"], runner=lambda c, w: calls.append((c, w)) or (0, "ok"))
    assert calls == [(["npm", "test"], str(tmp_path / "packages" / "ui"))]
    assert report.ok
    assert [layer["path"] for layer in report.to_dict()["layers"]] == ["packages/ui"]


def test_dotnet_discovery_prunes_fixtures_and_directory_symlinks(tmp_path):
    _node(tmp_path / "web", {"test": "tool"})
    fixture = tmp_path / "fixtures" / "sample"
    fixture.mkdir(parents=True)
    (fixture / "Sample.Tests.csproj").write_text("<Project />\n")
    (tmp_path / "linked").symlink_to(fixture, target_is_directory=True)
    calls = []
    report = v.verify(tmp_path, ["test"], runner=lambda c, w: calls.append((c, w)) or (0, "ok"))
    assert calls == [(["npm", "test"], str(tmp_path / "web"))]
    assert report.ok
    assert [layer["path"] for layer in report.to_dict()["layers"]] == ["web"]


def test_real_pytest_in_project_venv_writes_report_with_spaces(tmp_path):
    import sysconfig
    import xml.etree.ElementTree as ET

    project = tmp_path / "project with spaces"
    _python(project)
    env = project / ".venv"
    venv.EnvBuilder(with_pip=False).create(env)
    # Reuse this test runner's installed pytest without downloading packages.
    site_packages = next(env.glob("lib/python*/site-packages"))
    (site_packages / "runner-deps.pth").write_text(sysconfig.get_path("purelib") + "\n")
    (project / "test_environment.py").write_text(
        f"import sys\ndef test_project_python():\n    assert sys.prefix == {str(env)!r}\n"
    )
    report = v.verify(project, ["test"])
    assert report.ok, report.to_dict()
    junit = ET.parse(project / v.PYTEST_JUNIT_REPORT)
    assert [case.attrib["name"] for case in junit.iter("testcase")] == ["test_project_python"]
