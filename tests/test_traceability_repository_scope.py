"""Repository ID resolution and explicit vendored-source boundaries (#458, #471)."""

from __future__ import annotations

import json
import subprocess
from datetime import date

import check_traceability as ct
import pytest


def _git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True,
    ).stdout.strip()


@pytest.fixture
def repository(tmp_path, monkeypatch):
    monkeypatch.setenv("CHIEF_WIGGUM_USER_DIR", str(tmp_path / "cw-user"))
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "--initial-branch=main")
    _git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.com",
         "commit", "--allow-empty", "-m", "baseline")
    epic = repo / "docs" / "epics" / "selected"
    epic.mkdir(parents=True)
    (epic / "contracts.md").write_text("### CTR-local-001\n")
    return repo, epic


def _run(epic, source, capsys, *extra):
    rc = ct.main([str(epic), "--source", str(source), "--format", "json", *extra])
    captured = capsys.readouterr()
    return rc, json.loads(captured.out)


@pytest.mark.parametrize("layout", ["embedded", "sidecar", "source-subdir"])
@pytest.mark.parametrize("changed", [False, True])
def test_other_epic_ids_resolve_without_expanding_coverage(repository, capsys, layout, changed):
    repo, epic = repository
    if layout == "sidecar":
        ct.artifacts.elect(repo, "sidecar", "local")
        destination = ct.artifacts.Resolver.resolve(repo).epic_dir("selected")
        destination.parent.mkdir(parents=True)
        epic.rename(destination)
        epic = destination
    sibling = epic.parent / "other"
    sibling.mkdir()
    (sibling / "contracts.md").write_text("### CTR-OTHER-030\n### BR-other-001\n")
    source = repo
    if layout == "source-subdir":
        source = repo / "src"
        source.mkdir()
    path = source / "handler.py"
    path.write_text("# @cw-trace guards CTR-OTHER-030\nvalue = 1\n")
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.com",
         "commit", "-m", "existing cross-epic annotation")
    base = _git(repo, "rev-parse", "HEAD")
    # Only the implementation changes; the pre-existing annotation is untouched.
    path.write_text(path.read_text().replace("value = 1", "value = 2"))
    extra = ["--changed-since", base, "--gate-scope", "changed"] if changed else []
    rc, report = _run(epic, source, capsys, "--gate", "soundness", *extra)
    assert report["dangling"] == []
    assert rc == 0
    assert report["defined"] == {"CTR-local-001": "CTR"}
    assert report["uncovered_contracts"] == ["CTR-local-001"]
    assert report["untested_contracts"] == ["CTR-local-001"]
    assert report["orphan_business_rules"] == []

    # Resolved targets still obey direction rules; arbitrary fixture documents
    # cannot define IDs for the host repository.
    foreign = repo / "fixtures" / "contracts.md"
    foreign.parent.mkdir()
    foreign.write_text("### CTR-foreign-001\n")
    path.write_text("# @cw-trace verifies CTR-OTHER-030\n# @cw-trace guards CTR-foreign-001\n")
    rc, report = _run(epic, source, capsys, "--gate", "soundness", *extra)
    assert rc == 1
    assert [f["target"] for f in report["dangling"]] == ["CTR-foreign-001"]
    assert any("cannot originate from code" in f["reason"] for f in report["invalid_links"])


@pytest.mark.parametrize("changed", [False, True])
def test_exclusions_keep_fixture_bytes_and_neighbouring_findings(repository, capsys, changed):
    repo, epic = repository
    fixture_dir = repo / "fixtures" / "vendor"
    fixture_dir.mkdir(parents=True)
    fixture = fixture_dir / "copied.py"
    fixture.write_text("# @cw-trace guards CTR-foreign-001\n")
    original = fixture.read_bytes()
    (fixture_dir / "unsupported.php").write_text("<?php\n")
    other = repo / "copied.py"
    other.write_text("# @cw-trace guards CTR-foreign-002\n")
    neighbour = repo / "fixtures" / "vendor-extra.py"
    neighbour.write_text("# @cw-trace guards CTR-foreign-003\n")
    extra = ["--changed-since", "main", "--gate-scope", "changed"] if changed else []
    # Populate the emission cache before narrowing the source boundary.
    rc, _ = _run(epic, repo, capsys, "--gate", "soundness", *extra)
    assert rc == 1
    exclusions = ["--exclude", "./fixtures/vendor/", "--exclude", "copied.py"]
    rc, report = _run(epic, repo, capsys, "--gate", "soundness", *extra, *exclusions)
    assert rc == 1
    assert [f["file"] for f in report["dangling"]] == ["fixtures/vendor-extra.py"]
    assert not any("no emitter coverage" in w for w in report["warnings"])
    assert any("fixtures/vendor" in w for w in report["warnings"])
    neighbour.write_text("value = 1\n")
    rc, report = _run(epic, repo, capsys, "--gate", "soundness", *extra, *exclusions)
    assert rc == 0
    assert report["dangling"] == []
    assert fixture.read_bytes() == original
    # A later run without exclusions still sees the foreign annotations.
    rc, report = _run(epic, repo, capsys, "--gate", "soundness", *extra)
    assert rc == 1
    assert len(report["dangling"]) == 2


def test_exclusions_apply_when_writing_links(repository, capsys):
    repo, epic = repository
    (repo / "copied.py").write_text("# @cw-trace guards CTR-foreign-001\n")
    (repo / "handler.py").write_text("# @cw-trace guards CTR-local-001\n")
    links = repo / "links.json"
    rc, _ = _run(epic, repo, capsys, "--gate", "soundness", "--exclude", "copied.py",
                 "--write-links", "--links", str(links))
    assert rc == 0
    body = json.loads(links.read_text())
    assert {link["file"] for link in body["links"]} == {"handler.py"}


def test_dangling_grandfather_is_file_scoped_visible_and_expires(repository, capsys):
    repo, epic = repository
    fixture = repo / "copied.py"
    fixture.write_text("# @cw-trace guards CTR-foreign-001\n# @cw-trace guards CTR-foreign-002\n")
    (repo / "handler.py").write_text("# @cw-trace guards CTR-foreign-001\n")
    gf = repo / "grandfathered.json"
    gf.write_text(json.dumps({"schema": "grandfather/1", "entries": [{
        "id": "check_traceability:dangling:copied.py", "owner": "maintainer",
        "reason": "Verbatim upstream fixture", "expiry": "9999-12-31",
    }]}))
    rc, report = _run(epic, repo, capsys, "--gate", "soundness", "--grandfather", str(gf))
    assert [f["file"] for f in report["dangling"]] == ["handler.py"]
    assert rc == 1
    waived = report["grandfathered_contracts"]
    assert {f["target"] for f in waived} == {"CTR-foreign-001", "CTR-foreign-002"}
    assert all(f["file"] == "copied.py" and f["gap"] == "dangling" for f in waived)
    assert "copied.py" in ct.render_markdown(ct.check(epic, repo, grandfather_path=gf))
    (repo / "handler.py").write_text("value = 1\n")
    rc, _ = _run(epic, repo, capsys, "--gate", "soundness", "--grandfather", str(gf))
    assert rc == 0
    expired = ct.check(epic, repo, grandfather_path=gf, today=date(9999, 12, 31))
    assert expired.dangling == []  # the expiry date itself remains valid
    for expiry in ("2000-01-01", None, "invalid"):
        body = json.loads(gf.read_text())
        body["entries"][0]["expiry"] = expiry
        gf.write_text(json.dumps(body))
        expired = ct.check(epic, repo, grandfather_path=gf)
        assert len(expired.dangling) == 2
        assert len(expired.expired_grandfathers) == 2
        assert not expired.soundness_ok
        assert "EXPIRED grandfather" in ct.render_markdown(expired)


def test_exclusions_apply_to_external_link_statuses(repository, capsys):
    repo, epic = repository
    copied = repo / "copied.py"
    copied.write_text("def copied():\n    return 1\n")
    store = repo / "external-links.json"
    ct.external_links.add_link(store, repo, "copied.py", "copied", "guards",
                               ["CTR-foreign-001"], use_lsp=False)
    args = ["--gate", "soundness", "--external-links", str(store)]
    rc, report = _run(epic, repo, capsys, *args)
    assert rc == 1
    assert report["dangling"][0]["origin"] == "external"
    for state in ("ok", "suspect", "unresolved"):
        if state == "suspect":
            copied.write_text("def copied():\n    return 2\n")
        elif state == "unresolved":
            copied.unlink()
        rc, report = _run(epic, repo, capsys, *args, "--exclude", "copied.py")
        assert rc == 0
        assert report["dangling"] == []
        assert report["suspect_links"] == []
        assert report["external_link_store_error"] is None
        assert not any("unresolved:" in warning for warning in report["warnings"])


@pytest.mark.parametrize("path", ["../fixtures", "/fixtures"])
def test_exclusion_paths_must_be_source_relative(repository, capsys, path):
    repo, epic = repository
    assert ct.main([str(epic), "--source", str(repo), "--exclude", path]) == 2
    assert "relative to --source" in capsys.readouterr().err
