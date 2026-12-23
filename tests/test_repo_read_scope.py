"""Checkout boundaries are exercised through the production consult paths."""
import json
import shlex
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import consult_ai
import providers
import pytest
import repo_read_scope as read_scope

ANSWER = "Review complete: no correctness findings in the checked change."


@pytest.mark.parametrize("fragment", [
    "/)[1])", "/name)", "/name[", '/"name"', "/name,other",
    "/name=value", "/name+other", "/name*other", "/name{other}",
], ids=["reported-fragment", "parenthesis", "bracket", "quotes", "comma",
        "assignment", "addition", "glob", "braces"])
def test_non_reader_code_fragments_are_not_paths(tmp_path, monkeypatch, fragment):
    capture_provider(monkeypatch, codex_stream(
        {"type": "command_execution", "command": "tool " + shlex.quote(fragment)},
        {"type": "agent_message", "text": ANSWER},
    ))
    text, usage = consult_ai.consult_codex("Review", cwd=str(tmp_path))
    assert text == ANSWER
    assert usage.repo_scope["audit"] == "observed"
    assert usage.repo_scope["outside_reads"] == []


@pytest.mark.parametrize("interpreter", [
    "python -c", "python3 -c", "python3.12 -Ic", "node -e", "node --eval",
    "nodejs -p", "perl -e", "perl -ne", "perl -E",
], ids=["python", "python3", "python-version-flags", "node", "node-long",
        "node-print", "perl", "perl-bundled", "perl-features"])
def test_interpreter_inline_programs_are_opaque(tmp_path, monkeypatch, interpreter):
    # A bare slash must be excluded because it is source, not path punctuation.
    capture_provider(monkeypatch, codex_stream(
        {"type": "command_execution", "command": interpreter + " " + shlex.quote("/")},
        {"type": "agent_message", "text": ANSWER},
    ))
    text, usage = consult_ai.consult_codex("Review", cwd=str(tmp_path))
    assert text == ANSWER
    assert usage.repo_scope["audit"] == "observed"
    assert usage.repo_scope["outside_reads"] == []


@pytest.mark.parametrize("command", [
    "/opt/homebrew/opt/python@3.14/bin/python3.14 -B -c 'import sys; print(sys.version)'",
    "/bin/zsh -lc \"/opt/homebrew/opt/python@3.14/bin/python3.14 -m pytest -q tests\"",
    "/usr/local/bin/node -e 'console.log(1)'",
    "/usr/local/go/bin/go test ./...",
], ids=["homebrew-python", "homebrew-python-in-a-shell", "local-node", "local-go"])
def test_running_an_installed_program_is_not_a_read(tmp_path, monkeypatch, command):
    # A reviewer that runs the checkout's tests names the interpreter by its full path.
    capture_provider(monkeypatch, codex_stream(
        {"type": "command_execution", "command": command},
        {"type": "agent_message", "text": ANSWER},
    ))
    text, usage = consult_ai.consult_codex("Review", cwd=str(tmp_path))
    assert text == ANSWER
    assert usage.repo_scope["audit"] == "observed"
    assert usage.repo_scope["outside_reads"] == []


@pytest.mark.parametrize("command,target", [
    ("cat /opt/homebrew/etc/some.conf", "/opt/homebrew/etc/some.conf"),
    ("/opt/homebrew/bin/python3 /outside/script.py", "/outside/script.py"),
    ("/opt/homebrew/bin/rg key ../other", "../other"),
    ("/opt/homebrew/../../outside/tool", "/outside/tool"),
    ("../other/tool", "../other/tool"),
    ("~/tools/run", "~/tools/run"),
], ids=["read-under-homebrew", "script-operand", "search-operand", "dot-dot", "sibling", "home"])
def test_an_installed_program_does_not_excuse_what_it_reads(tmp_path, monkeypatch, command, target):
    capture_provider(monkeypatch, codex_stream(
        {"type": "command_execution", "command": command},
        {"type": "agent_message", "text": ANSWER},
    ))
    with pytest.raises(read_scope.ScopeViolation) as raised:
        consult_ai.consult_codex("Review", cwd=str(tmp_path))
    expected = str((tmp_path / Path(target).expanduser()).resolve())
    assert [f["path"] for f in raised.value.repo_scope["outside_reads"]] == [expected]


@pytest.mark.parametrize("command,target", [
    ("cat ../other/file", "../other/file"),
    ("ls /etc", "/etc"),
    ("cd .. && cat file", "../file"),
    ("sh -c 'cat ../other/file'", "../other/file"),
    ("tool ../other/file", "../other/file"),
    ("tool --input=../other/file", "../other/file"),
    ("tool /outside/file", "/outside/file"),
    ("tool '../other/file (copy)[1]'", "../other/file (copy)[1]"),
    ("cat '../other/file)[1])'", "../other/file)[1])"),
    ("python -c '\"/\"' ../other/file", "../other/file"),
    ("node -e '\"/\"' ../other/file", "../other/file"),
    ("perl -e '\"/\"' ../other/file", "../other/file"),
    ("sed -n '/api/p' ../other/file", "../other/file"),
    ("awk '/api/ {print $0}' ../other/file", "../other/file"),
], ids=["cat", "ls", "cd", "shell", "unknown-relative", "unknown-option",
        "unknown-absolute", "balanced-path", "reader-punctuation", "python-operand",
        "node-operand", "perl-operand", "sed-operand", "awk-operand"])
def test_outside_operands_still_fail_closed(tmp_path, monkeypatch, command, target):
    capture_provider(monkeypatch, codex_stream(
        {"type": "command_execution", "command": command},
        {"type": "agent_message", "text": ANSWER},
    ))
    with pytest.raises(RuntimeError, match="outside") as caught:
        consult_ai.consult_codex("Review", cwd=str(tmp_path))
    assert {"path": str((tmp_path / target).resolve()), "source": "command"} in (
        caught.value.repo_scope["outside_reads"]
    )


@pytest.mark.parametrize("command", [
    "python3 - <<'PY'\nprint(1 / 2)\nPY",
    'python3 - <<PY\nsep = "/"\nPY',
    "python3 - <<'PY'\n'/'.join(parts)\nPY",
    "python3 - <<'PY'\nprint(1 / 2); print(3 / 4)\nPY",
    "python3 - <<'PY'\nprint('can\\'t /')\nPY",
    "python3 - <<-PY\n\tprint(1 / 2)\n\tPY",
    "python3 - <<FIRST <<'SECOND'\n1 / 2\nFIRST\n3 / 4\nSECOND",
    '/bin/bash -lc ' + shlex.quote("python3 - <<'PY'\nprint(1 / 2)\nPY"),
], ids=["division", "literal", "join", "source-semicolon", "source-quote",
        "tab-stripped", "multiple", "bash-wrapper"])
def test_heredoc_source_is_opaque_but_surrounding_reads_are_audited(
    tmp_path, monkeypatch, command,
):
    capture_provider(monkeypatch, codex_stream(
        {"type": "command_execution", "command": command},
        {"type": "agent_message", "text": ANSWER},
    ))
    text, usage = consult_ai.consult_codex("Review", cwd=str(tmp_path))
    assert text == ANSWER
    assert usage.repo_scope["outside_reads"] == []

    # Skipping a body must preserve commands on both sides of it.
    capture_provider(monkeypatch, codex_stream(
        {"type": "command_execution", "command":
         "cat ../before; " + command + "\ncat ../after"},
        {"type": "agent_message", "text": ANSWER},
    ))
    with pytest.raises(RuntimeError, match="outside") as caught:
        consult_ai.consult_codex("Review", cwd=str(tmp_path))
    assert caught.value.repo_scope["outside_reads"] == [
        {"path": str((tmp_path / "../before").resolve()), "source": "command"},
        {"path": str((tmp_path / "../after").resolve()), "source": "command"},
    ]


@pytest.mark.parametrize("command", [
    "python3 script.py -c ../other/file",
    "node --eval=/ ../other/file",
], ids=["script-flags", "eval-equals"])
def test_interpreter_source_options_do_not_hide_outside_operands(
    tmp_path, monkeypatch, command,
):
    capture_provider(monkeypatch, codex_stream(
        {"type": "command_execution", "command": command},
        {"type": "agent_message", "text": ANSWER},
    ))
    with pytest.raises(RuntimeError, match="outside") as caught:
        consult_ai.consult_codex("Review", cwd=str(tmp_path))
    assert caught.value.repo_scope["outside_reads"] == [
        {"path": str((tmp_path / "../other/file").resolve()), "source": "command"},
    ]


def codex_stream(*items):
    return "\n".join(json.dumps({"type": "item.completed", "item": item}) for item in items)


def capture_provider(monkeypatch, stdout):
    calls = []

    def run(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return stdout, ""

    monkeypatch.setattr(consult_ai, "_run_capture", run)
    return calls


def test_codex_requests_checkout_read_policy_and_boundary_prompt(tmp_path, monkeypatch):
    calls = capture_provider(monkeypatch, codex_stream({"type": "agent_message", "text": ANSWER}))
    _, usage = consult_ai.consult_codex("Review the repository", cwd=str(tmp_path))
    cmd, kwargs = calls[0]
    config = {}
    for i, arg in enumerate(cmd):
        if arg == "-c":
            config.update(tomllib.loads(cmd[i + 1]))
    profile = config["permissions"][config["default_permissions"]]
    assert profile["filesystem"][str(tmp_path)] == "read"
    assert profile["filesystem"][":minimal"] == "read"
    assert ":root" not in profile["filesystem"] or profile["filesystem"][":root"] == "deny"
    assert profile["network"]["enabled"] is False
    assert config["approval_policy"] == "never"
    assert "--sandbox" not in cmd  # legacy sandbox overrides read profiles
    assert "--ignore-user-config" in cmd and "--strict-config" in cmd
    assert "stay inside" in kwargs["input_text"].lower()
    assert "sibling" in kwargs["input_text"].lower()
    assert str(tmp_path) in kwargs["input_text"]
    assert usage.repo_scope["scope"] == "enforced"


@pytest.mark.parametrize("target", ["../export", "~/.local-data/export", "/outside/export"])
def test_codex_outside_read_is_a_failed_consult(tmp_path, monkeypatch, target):
    stream = codex_stream(
        {"type": "command_execution", "command": f"cat {target}", "exit_code": 0},
        {"type": "agent_message", "text": ANSWER},
    )
    capture_provider(monkeypatch, stream)
    with pytest.raises(RuntimeError, match="outside") as caught:
        consult_ai.consult_codex("Review the repository", cwd=str(tmp_path))
    assert caught.value.repo_scope["outside_reads"][0]["path"].endswith("export")


def test_codex_symlink_read_is_reported_as_outside(tmp_path, monkeypatch):
    root = tmp_path / "checkout"
    root.mkdir()
    outside = tmp_path / "export"
    outside.write_text("synthetic fixture")
    (root / "linked.txt").symlink_to(outside)
    capture_provider(monkeypatch, codex_stream(
        {"type": "command_execution", "command": "cat linked.txt", "exit_code": 0},
        {"type": "agent_message", "text": ANSWER},
    ))
    with pytest.raises(RuntimeError, match="outside"):
        consult_ai.consult_codex("Review the repository", cwd=str(root))


def test_review_plan_naming_outside_directory_is_not_green(tmp_path, monkeypatch):
    capture_provider(monkeypatch, codex_stream(
        {"type": "agent_message", "text": "Plan: inspect ../other-checkout for additional context."},
    ))
    with pytest.raises(RuntimeError, match="outside"):
        consult_ai.consult_codex("Review the repository", cwd=str(tmp_path))


def test_inside_reads_have_a_report_without_copying_read_contents(tmp_path, monkeypatch):
    capture_provider(monkeypatch, codex_stream(
        {"type": "command_execution", "command": "cat README.md", "aggregated_output": "fixture contents"},
        {"type": "agent_message", "text": ANSWER},
    ))
    text, usage = consult_ai.consult_codex("Review the repository", cwd=str(tmp_path))
    assert text == ANSWER
    assert usage.repo_scope["outside_reads"] == []
    assert usage.repo_scope["audit"] == "observed"
    assert "fixture contents" not in json.dumps(usage.repo_scope)


@pytest.mark.parametrize("tool", ["gemini", "claude"])
def test_other_cli_seats_request_checkout_scope_honestly(tmp_path, monkeypatch, tool):
    calls = capture_provider(monkeypatch, json.dumps({"response": ANSWER, "result": ANSWER}))
    _, usage = getattr(consult_ai, f"consult_{tool}")("Review the repository", cwd=str(tmp_path))
    assert "stay inside" in calls[0][1]["input_text"].lower()
    assert usage.repo_scope["scope"] == ("enforced" if tool == "claude" else "requested")
    assert usage.repo_scope["audit"] == "unavailable"


def test_single_cli_writes_audit_on_scope_failure(tmp_path, monkeypatch):
    prompt = tmp_path / "prompt.md"
    prompt.write_text("Review the following change carefully. " * 10)
    output = tmp_path / "review.md"
    capture_provider(monkeypatch, codex_stream(
        {"type": "command_execution", "command": "ls ../sibling", "exit_code": 0},
        {"type": "agent_message", "text": ANSWER},
    ))
    monkeypatch.setattr(sys, "argv", ["consult_ai.py", "codex", str(prompt), "--cwd", str(tmp_path), "-o", str(output)])
    with pytest.raises(SystemExit) as caught:
        consult_ai.main()
    assert caught.value.code == 1
    report = json.loads(Path(str(output) + ".repo-scope.json").read_text())
    assert report["outside_reads"]
    assert "outside" in output.read_text()


def test_role_manifest_retains_failed_scope_audit_without_retry(tmp_path, monkeypatch):
    capture_provider(monkeypatch, codex_stream(
        {"type": "command_execution", "command": "ls ..", "exit_code": 0},
        {"type": "agent_message", "text": ANSWER},
    ))
    config = {"providers": {"codex": {"type": "tool", "tool": "codex", "enabled": True}},
              "roles": {"reviewer": {"required": ["codex"]}}}
    plan = providers.plan_role("reviewer", config)
    manifest = providers.run_role_quorum(plan, lambda p: consult_ai.consult_provider(
        p, "Review the repository", None, str(tmp_path)), tmp_path / "out")
    assert manifest.ok is False
    result = manifest.to_dict()["results"][0]
    assert result["attempts"] == 1
    assert result["repo_scope"]["scope"] == "enforced"
    assert result["repo_scope"]["outside_reads"]


def test_role_manifest_records_no_scope_for_prompt_only_provider(tmp_path):
    config = {"providers": {"text": {"type": "tool", "tool": "openrouter", "enabled": True}},
              "roles": {"reviewer": {"required": ["text"]}}}
    manifest = providers.run_role_quorum(providers.plan_role("reviewer", config), lambda p: ANSWER, tmp_path)
    assert manifest.to_dict()["results"][0]["repo_scope"]["scope"] == "none"


def test_native_codex_policy_blocks_sibling_and_symlink_reads(tmp_path):
    if not shutil.which("codex"):
        pytest.skip("native Codex CLI not installed")
    from repo_read_scope import codex_scope_args
    root = tmp_path / "checkout"
    root.mkdir()
    (root / "inside").write_text("public fixture")
    outside = tmp_path / "outside"
    outside.write_text("synthetic private fixture")
    (root / "link").symlink_to(outside)
    (tmp_path / "sibling").mkdir()
    probe = "cat inside && ! cat ../outside && ! cat link && ! ls ../sibling && (ls .. || true)"
    result = subprocess.run(["codex", "sandbox", "-C", str(root), "-P", "cw-review",
                             *codex_scope_args(str(root)), "--", "/bin/sh", "-c", probe],
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert "public fixture" in result.stdout
    assert "synthetic private fixture" not in result.stdout
    assert "outside" not in result.stdout and "sibling" not in result.stdout


def test_shell_wrapped_symlink_read_is_reported(tmp_path, monkeypatch):
    root = tmp_path / "checkout"
    root.mkdir()
    (root / "link").symlink_to(tmp_path / "outside")
    capture_provider(monkeypatch, codex_stream(
        {"type": "command_execution", "command": "/bin/bash -lc 'cat link'", "exit_code": 0},
        {"type": "agent_message", "text": ANSWER},
    ))
    with pytest.raises(RuntimeError, match="outside") as caught:
        consult_ai.consult_codex("Review the repository", cwd=str(root))
    assert any(f["path"] == str(tmp_path / "outside") for f in caught.value.repo_scope["outside_reads"])


def test_failed_turn_still_reports_outside_read(tmp_path, monkeypatch):
    stream = codex_stream({"type": "command_execution", "command": "cat ../export", "exit_code": 0})
    stream += '\n' + json.dumps({"type": "turn.failed", "error": {"message": "provider failed"}})
    capture_provider(monkeypatch, stream)
    with pytest.raises(RuntimeError) as caught:
        consult_ai.consult_codex("Review the repository", cwd=str(tmp_path))
    assert caught.value.repo_scope["outside_reads"]


def test_optional_seat_outside_plan_fails_the_role(tmp_path, monkeypatch):
    config = {"providers": {"codex": {"type": "tool", "tool": "codex", "enabled": True},
                            "text": {"type": "tool", "tool": "openrouter", "enabled": True}},
              "roles": {"reviewer": {"required": ["text"], "optional": ["codex"]}}}
    capture_provider(monkeypatch, codex_stream({"type": "agent_message", "text": "Plan: read ../other-checkout."}))
    def execute(provider):
        if provider.name == "text":
            return ANSWER
        return consult_ai.consult_provider(provider, "Review the repository", None, str(tmp_path))
    manifest = providers.run_role_quorum(providers.plan_role("reviewer", config), execute, tmp_path / "out")
    assert manifest.ok is False
    assert any(r.repo_scope and r.repo_scope["outside_reads"] for r in manifest.results)


def test_shell_runtime_is_allowed_while_repo_reads_are_audited(tmp_path, monkeypatch):
    capture_provider(monkeypatch, codex_stream(
        {"type": "command_execution", "command": "/bin/bash -lc 'cat README.md'", "exit_code": 0},
        {"type": "agent_message", "text": ANSWER},
    ))
    text, usage = consult_ai.consult_codex("Review the repository", cwd=str(tmp_path))
    assert text == ANSWER
    assert usage.repo_scope["outside_reads"] == []


def test_claude_tool_trace_lists_outside_reads(tmp_path, monkeypatch):
    stream = '\n'.join(json.dumps(e) for e in [
        {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Read", "input": {"file_path": "../export"}}]}},
        {"type": "result", "result": ANSWER},
    ])
    capture_provider(monkeypatch, stream)
    with pytest.raises(RuntimeError, match="outside") as caught:
        consult_ai.consult_claude("Review the repository", cwd=str(tmp_path))
    assert caught.value.repo_scope["scope"] == "enforced"
    assert caught.value.repo_scope["audit"] == "observed"
    assert caught.value.repo_scope["outside_reads"][0]["path"] == str(tmp_path.parent / "export")


def test_interactive_delegate_receives_boundary_and_reports_requested_scope(tmp_path, monkeypatch):
    result = tmp_path / "result.md"
    result.write_text(ANSWER)
    prompts = []
    def run(cmd, **kwargs):
        prompts.append(Path(cmd[cmd.index("--prompt-file") + 1]).read_text())
        return f"RESULT={result}\n", ""
    monkeypatch.setattr(consult_ai, "_run_capture", run)
    monkeypatch.setattr(consult_ai, "_stop_delegate_session", lambda _: None)
    _, usage = consult_ai.consult_claude_interactive("Review the repository", cwd=str(tmp_path))
    assert "stay inside" in prompts[0]
    assert usage.repo_scope["scope"] == "requested"
    assert usage.repo_scope["audit"] == "unavailable"


def test_vertex_reader_gets_boundary_and_enforced_scope(tmp_path, monkeypatch):
    from test_consult_ai import _mock_vertex_sdk
    captured = {}
    _mock_vertex_sdk(monkeypatch, captured)
    _, usage = consult_ai.consult_gemini_vertex("Review the repository", cwd=str(tmp_path))
    assert "stay inside" in captured["contents"]
    assert usage.repo_scope["scope"] == "enforced"
    assert usage.repo_scope["root"] == str(tmp_path)


def test_claude_uses_restricted_file_tools_for_checkout_reads(tmp_path, monkeypatch):
    calls = capture_provider(monkeypatch, json.dumps({"type": "result", "result": ANSWER}))
    _, usage = consult_ai.consult_claude("Review the repository", cwd=str(tmp_path))
    cmd = calls[0][0]
    assert "--restricted" in cmd
    assert "--strict-mcp-config" in cmd
    assert set(cmd[cmd.index("--tools") + 1].split(",")) == {"Read", "Glob", "Grep"}
    assert cmd[cmd.index("--permission-mode") + 1] == "dontAsk"
    assert usage.repo_scope["scope"] == "enforced"


def test_plan_with_bare_parent_directory_is_not_green(tmp_path, monkeypatch):
    capture_provider(monkeypatch, codex_stream({"type": "agent_message", "text": "Plan: list .. for related checkouts."}))
    with pytest.raises(RuntimeError, match="outside"):
        consult_ai.consult_codex("Review the repository", cwd=str(tmp_path))


def test_nonzero_provider_exit_keeps_scope_and_outside_audit(tmp_path, monkeypatch):
    stream = codex_stream({"type": "command_execution", "command": "cat ../export", "exit_code": 0})
    def run(cmd, **kwargs):
        raise subprocess.CalledProcessError(2, cmd, output=stream)
    monkeypatch.setattr(consult_ai, "_run_capture", run)
    config = {"providers": {"codex": {"type": "tool", "tool": "codex", "enabled": True}},
              "roles": {"reviewer": {"required": ["codex"]}}}
    manifest = providers.run_role_quorum(providers.plan_role("reviewer", config),
        lambda p: consult_ai.consult_provider(p, "Review", None, str(tmp_path)), tmp_path / "out")
    result = manifest.to_dict()["results"][0]
    assert result["repo_scope"]["scope"] == "enforced"
    assert result["repo_scope"]["outside_reads"][0]["path"] == str(tmp_path.parent / "export")
    assert result["attempts"] == 1


def test_compound_commands_audit_later_relative_symlink_reads(tmp_path, monkeypatch):
    root = tmp_path / "checkout"
    root.mkdir()
    (root / "link").symlink_to(tmp_path / "outside")
    capture_provider(monkeypatch, codex_stream(
        {"type": "command_execution", "command": "/bin/bash -lc 'cat README.md && cat link'", "exit_code": 0},
        {"type": "agent_message", "text": ANSWER},
    ))
    with pytest.raises(RuntimeError, match="outside") as caught:
        consult_ai.consult_codex("Review", cwd=str(root))
    assert caught.value.repo_scope["outside_reads"][0]["path"] == str(tmp_path / "outside")


def test_changing_directory_inside_checkout_keeps_parent_read_inside(tmp_path, monkeypatch):
    (tmp_path / "scripts").mkdir()
    capture_provider(monkeypatch, codex_stream(
        {"type": "command_execution", "command": "/bin/bash -lc 'cd scripts && cat ../README.md'", "exit_code": 0},
        {"type": "agent_message", "text": ANSWER},
    ))
    text, usage = consult_ai.consult_codex("Review", cwd=str(tmp_path))
    assert text == ANSWER
    assert usage.repo_scope["outside_reads"] == []


def test_invalid_provider_answer_keeps_applied_scope_in_manifest(tmp_path, monkeypatch):
    capture_provider(monkeypatch, codex_stream({"type": "agent_message", "text": "ok"}))
    config = {"providers": {"codex": {"type": "tool", "tool": "codex", "enabled": True}},
              "roles": {"reviewer": {"required": ["codex"]}}}
    manifest = providers.run_role_quorum(providers.plan_role("reviewer", config),
        lambda p: consult_ai.consult_provider(p, "Review", None, str(tmp_path)),
        tmp_path / "out", max_attempts=1)
    assert not manifest.ok
    assert manifest.to_dict()["results"][0]["repo_scope"]["scope"] == "enforced"


def test_failed_claude_process_retains_outside_tool_trace(tmp_path, monkeypatch):
    stream = json.dumps({"type": "assistant", "message": {"content": [
        {"type": "tool_use", "name": "Read", "input": {"file_path": "../export"}}]}})
    def run(cmd, **kwargs):
        raise subprocess.CalledProcessError(2, cmd, output=stream)
    monkeypatch.setattr(consult_ai, "_run_capture", run)
    with pytest.raises(RuntimeError, match="outside") as caught:
        consult_ai.consult_claude("Review", cwd=str(tmp_path))
    assert caught.value.repo_scope["outside_reads"][0]["path"] == str(tmp_path.parent / "export")


@pytest.mark.parametrize("answer", [
    "No P1 / P2 findings... the export under ~/.chief-wiggum/ is out of scope.",
    "The review looks fine... no findings.",
    "The /api/orders route returns the documented response.",
    "Do not read ~/.chief-wiggum/; that directory is outside the checkout.",
    "Repro command for the operator: cat /outside/export",
], ids=["finding-repro", "ellipsis", "route", "forbidden-path", "operator-repro"])
def test_review_mentions_are_allowed_but_outside_read_plans_fail(tmp_path, monkeypatch, answer):
    capture_provider(monkeypatch, codex_stream({"type": "agent_message", "text": answer}))
    text, usage = consult_ai.consult_codex("Review", cwd=str(tmp_path))
    assert text == answer
    assert usage.repo_scope["outside_reads"] == []

    capture_provider(monkeypatch, codex_stream({
        "type": "agent_message", "text": "Plan: inspect /outside/export for additional context.",
    }))
    with pytest.raises(RuntimeError, match="outside") as caught:
        consult_ai.consult_codex("Review", cwd=str(tmp_path))
    assert {"path": "/outside/export", "source": "response"} in caught.value.repo_scope["outside_reads"]


@pytest.mark.parametrize("command", [
    "sed -n '1,/^def/p' {file}",
    "sed -n -e '/orders/p' {file}",
    "rg -g '!**/node_modules/**' pattern {file}",
    "rg --glob='!**/node_modules/**' pattern {file}",
    "rg '/api/orders' {file}",
    "rg -e '/api/orders' {file}",
    "grep -E '/api/orders' {file}",
    "awk '/api/ {{print $0}}' {file}",
    "rg -e '/api/orders' -f {file} README.md",
    "sed -n -e '/orders/p' -f {file} README.md",
    "grep -e '/api/orders' --file={file} README.md",
    "awk -v 'route=/api/orders' -f {file} README.md",
], ids=["sed-range", "sed-expression", "rg-glob", "rg-glob-equals", "rg-pattern",
        "rg-regexp", "grep-pattern", "awk-program", "rg-pattern-file", "sed-script-file",
        "grep-pattern-file", "awk-program-file"])
def test_search_patterns_are_allowed_but_symlink_operands_fail(tmp_path, monkeypatch, command):
    import shlex

    root = tmp_path / "checkout"
    root.mkdir()
    (root / "README.md").write_text("synthetic fixture")
    outside = tmp_path / "export"
    outside.write_text("synthetic outside fixture")
    (root / "link").symlink_to(outside)

    def stream(filename):
        shell_command = "/bin/bash -lc " + shlex.quote(command.format(file=filename))
        return codex_stream(
            {"type": "command_execution", "command": shell_command, "exit_code": 0},
            {"type": "agent_message", "text": ANSWER},
        )

    capture_provider(monkeypatch, stream("README.md"))
    text, usage = consult_ai.consult_codex("Review", cwd=str(root))
    assert text == ANSWER
    assert usage.repo_scope["audit"] == "observed"
    assert usage.repo_scope["outside_reads"] == []

    capture_provider(monkeypatch, stream("link"))
    with pytest.raises(RuntimeError, match="outside") as caught:
        consult_ai.consult_codex("Review", cwd=str(root))
    assert {"path": str(outside), "source": "command"} in caught.value.repo_scope["outside_reads"]
