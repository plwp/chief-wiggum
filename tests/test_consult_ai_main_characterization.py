"""Characterization tests for ``consult_ai.main`` (local#8226).

They pin what the command line does as seen from outside: exit codes, the
exact words on stdout and stderr, the files written, and what each provider
is called with. They drive ``main()`` through ``sys.argv`` and replace only
the providers, through the ``consult_ai.TOOLS`` table.
"""
from __future__ import annotations

import json
import subprocess
import sys

import consult_ai
import pytest

PROMPT_TEXT = (
    "Review this change for correctness, safety, and completeness before "
    "merging. Consider edge cases, error handling, and how it interacts "
    "with existing code paths in the surrounding module. Call out anything "
    "that looks unsound or incomplete."
)
ANSWER = "a substantive response from the provider"


def _prompt(tmp_path, text=PROMPT_TEXT):
    path = tmp_path / "prompt.md"
    path.write_text(text)
    return path


def _run(monkeypatch, *argv):
    """Run main() with ``argv``; return its exit code (0 when it returns)."""
    monkeypatch.setattr(sys, "argv", ["consult_ai.py", *map(str, argv)])
    try:
        consult_ai.main()
    except SystemExit as exc:
        return exc.code
    return 0


def _recording_tool(monkeypatch, name="codex", *, usage=None, raises=None):
    """Replace one single-tool provider with a recorder of its call."""
    calls = []

    def tool(prompt, **kwargs):
        calls.append((prompt, kwargs))
        if raises is not None:
            raise raises
        return ANSWER, usage or consult_ai.Usage()

    monkeypatch.setitem(consult_ai.TOOLS, name, tool)
    return calls


@pytest.fixture(autouse=True)
def _quiet_environment(monkeypatch):
    for name in ("CW_FACTORY_LOG", "CW_TELEMETRY", "CW_CONSULT_TIMEOUT", "CW_CONSULT_TIMEOUT_CODEX",
                 "CW_CONSULT_TIMEOUT_GEMINI"):
        monkeypatch.delenv(name, raising=False)


def _telemetry_log(tmp_path, monkeypatch):
    """Turn telemetry on, to a file; return a reader of the events in it."""
    log = tmp_path / "events.jsonl"
    monkeypatch.setenv("CW_FACTORY_LOG", str(log))
    return lambda: [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


# --- argument checks ---------------------------------------------------------


def test_unknown_tool_is_a_usage_error_naming_the_known_tools(tmp_path, monkeypatch, capsys):
    code = _run(monkeypatch, "nope", _prompt(tmp_path))

    assert code == 2
    expected = f"unknown tool 'nope'; expected one of: {', '.join(sorted(consult_ai.TOOLS))}"
    captured = capsys.readouterr()
    assert expected in captured.err
    assert captured.out == ""


def test_tool_without_a_prompt_file_is_a_usage_error(monkeypatch, capsys):
    calls = _recording_tool(monkeypatch)

    code = _run(monkeypatch, "codex")

    assert code == 2
    captured = capsys.readouterr()
    assert "<prompt_file> is required when consulting a tool" in captured.err
    assert captured.out == ""
    assert calls == []


def test_role_without_output_dir_is_a_usage_error(tmp_path, monkeypatch, capsys):
    code = _run(monkeypatch, "--role", "reviewer", _prompt(tmp_path))

    assert code == 2
    captured = capsys.readouterr()
    assert "--role requires --output-dir" in captured.err
    assert captured.out == ""


def test_role_with_single_output_names_the_output_dir_rule(tmp_path, monkeypatch, capsys):
    code = _run(
        monkeypatch, "--role", "reviewer", _prompt(tmp_path),
        "--output-dir", tmp_path / "out", "-o", tmp_path / "one.md",
    )

    assert code == 2
    captured = capsys.readouterr()
    assert (
        "--role writes one file per provider and requires --output-dir, not -o/--output"
        in captured.err
    )
    assert captured.out == ""


def test_zdr_on_a_tool_other_than_openrouter_is_a_usage_error(tmp_path, monkeypatch, capsys):
    calls = _recording_tool(monkeypatch)

    code = _run(monkeypatch, "codex", _prompt(tmp_path), "--zdr")

    assert code == 2
    captured = capsys.readouterr()
    assert "--zdr applies only to the openrouter tool" in captured.err
    assert captured.out == ""
    assert calls == []


def test_missing_prompt_file_is_reported_before_the_zdr_check(tmp_path, monkeypatch, capsys):
    missing = tmp_path / "absent.md"

    code = _run(monkeypatch, "codex", missing, "--zdr", "-o", tmp_path / "response.md")

    assert code == 1
    assert capsys.readouterr().err == f"Prompt file not found: {missing}\n"
    assert not (tmp_path / "response.md").exists()


# --- prompt assembly ---------------------------------------------------------


def test_missing_prompt_file_exits_one_without_calling_the_tool(tmp_path, monkeypatch, capsys):
    calls = _recording_tool(monkeypatch)
    missing = tmp_path / "absent.md"

    code = _run(monkeypatch, "codex", missing, "-o", tmp_path / "response.md")

    assert code == 1
    captured = capsys.readouterr()
    assert captured.err == f"Prompt file not found: {missing}\n"
    assert captured.out == ""
    assert calls == []
    assert not (tmp_path / "response.md").exists()


def test_short_prompt_refusal_states_the_size_and_the_floor(tmp_path, monkeypatch, capsys):
    calls = _recording_tool(monkeypatch)
    prompt = _prompt(tmp_path, "  tiny  \n")

    code = _run(monkeypatch, "codex", prompt, "-o", tmp_path / "response.md")

    assert code == 1
    assert capsys.readouterr().err == (
        f"Error: assembled prompt from {prompt} is only 4 "
        f"bytes (minimum {consult_ai.MIN_PROMPT_BYTES}) — refusing to consult. This is "
        "the signature of a truncated or empty prompt; fix the prompt before "
        "spending a provider call on it.\n"
    )
    assert calls == []
    assert not (tmp_path / "response.md").exists()


def test_prompt_floor_counts_utf8_bytes_not_characters(tmp_path, monkeypatch):
    calls = _recording_tool(monkeypatch)
    text = "é" * (consult_ai.MIN_PROMPT_BYTES // 2)

    code = _run(monkeypatch, "codex", _prompt(tmp_path, text))

    assert code == 0
    assert [prompt for prompt, _ in calls] == [text]


def test_context_file_is_appended_under_a_context_heading(tmp_path, monkeypatch):
    calls = _recording_tool(monkeypatch)
    context = tmp_path / "context.md"
    context.write_text("\nthe surrounding facts\n")

    code = _run(monkeypatch, "codex", _prompt(tmp_path, f"\n{PROMPT_TEXT}\n"), "--context", context)

    assert code == 0
    assert calls[0][0] == f"\n{PROMPT_TEXT}\n\n\n---\nContext:\n\nthe surrounding facts\n"


def test_missing_context_file_leaves_the_prompt_unchanged(tmp_path, monkeypatch):
    calls = _recording_tool(monkeypatch)
    text = f"\n{PROMPT_TEXT}\n"

    code = _run(monkeypatch, "codex", _prompt(tmp_path, text), "--context", tmp_path / "absent.md")

    assert code == 0
    assert calls[0][0] == text


# --- single tool: what the provider is called with ---------------------------


def test_single_tool_is_called_with_model_cwd_and_timeout(tmp_path, monkeypatch):
    calls = _recording_tool(monkeypatch, "gemini")
    other_calls = _recording_tool(monkeypatch, "codex")

    code = _run(
        monkeypatch, "gemini", _prompt(tmp_path),
        "--model", "some-model", "--cwd", tmp_path, "--timeout", "77",
    )

    assert code == 0
    assert calls == [(PROMPT_TEXT, {"model": "some-model", "cwd": str(tmp_path), "timeout": 77})]
    assert other_calls == []


def test_single_tool_defaults_pass_no_model_cwd_or_timeout(tmp_path, monkeypatch):
    calls = _recording_tool(monkeypatch, "gemini")
    other_calls = _recording_tool(monkeypatch, "codex")

    _run(monkeypatch, "gemini", _prompt(tmp_path))

    assert calls == [(PROMPT_TEXT, {"model": None, "cwd": None, "timeout": None})]
    assert other_calls == []


def test_zdr_passes_the_zero_retention_routing_to_openrouter(tmp_path, monkeypatch):
    calls = _recording_tool(monkeypatch, "openrouter")

    code = _run(monkeypatch, "openrouter", _prompt(tmp_path), "--zdr")

    assert code == 0
    assert calls[0][1]["routing"] == {"zdr": True, "data_collection": "deny"}


def test_openrouter_without_zdr_gets_no_routing_argument(tmp_path, monkeypatch):
    calls = _recording_tool(monkeypatch, "openrouter")

    _run(monkeypatch, "openrouter", _prompt(tmp_path), "--model", "some/model")

    assert "routing" not in calls[0][1]


def test_single_tool_telemetry_carries_tool_model_cwd_usage_and_ticket(tmp_path, monkeypatch):
    usage = consult_ai.Usage(resolved_model="billed-model", tokens_in=7, tokens_out=3)
    _recording_tool(monkeypatch, usage=usage)
    events = _telemetry_log(tmp_path, monkeypatch)

    _run(
        monkeypatch, "codex", _prompt(tmp_path),
        "--model", "some-model", "--cwd", tmp_path, "--ticket", "42",
    )

    [event] = events()
    expected = {
        "provider": "codex", "requested_model": "some-model", "name": "billed-model",
        "repo": tmp_path.name, "tokens_in": 7, "tokens_out": 3, "ticket": "42",
    }
    assert {key: event.get(key) for key in expected} == expected


@pytest.mark.parametrize("output", [(), ("-o", "response.md")], ids=["stdout", "file"])
def test_failed_single_tool_emits_no_telemetry(tmp_path, monkeypatch, output):
    monkeypatch.chdir(tmp_path)
    _recording_tool(monkeypatch, raises=RuntimeError("no answer"))
    events = _telemetry_log(tmp_path, monkeypatch)

    code = _run(monkeypatch, "codex", _prompt(tmp_path), *output)

    assert code == 1
    assert events() == []


# --- single tool: where the answer goes --------------------------------------


def test_answer_goes_to_stdout_and_scope_to_stderr_without_output(tmp_path, monkeypatch, capsys):
    calls = _recording_tool(monkeypatch)

    code = _run(monkeypatch, "codex", _prompt(tmp_path))

    assert code == 0
    assert len(calls) == 1
    captured = capsys.readouterr()
    assert captured.out == ANSWER + "\n"
    assert captured.err == (
        "Repo read scope: " + json.dumps(consult_ai.read_scope.no_scope(), indent=2) + "\n"
    )


def test_answer_and_scope_report_go_to_files_with_output(tmp_path, monkeypatch, capsys):
    scope = {"scope": "enforced", "root": "/somewhere", "audit": "observed", "outside_reads": []}
    calls = _recording_tool(monkeypatch, usage=consult_ai.Usage(repo_scope=scope))
    out = tmp_path / "response.md"

    code = _run(monkeypatch, "codex", _prompt(tmp_path), "-o", out)

    assert code == 0
    assert len(calls) == 1
    captured = capsys.readouterr()
    assert captured.out == f"OK: codex response written to {out}\n"
    assert captured.err == ""
    assert out.read_text() == ANSWER
    assert (tmp_path / "response.md.repo-scope.json").read_text() == json.dumps(scope, indent=2) + "\n"


# --- single tool: failures ---------------------------------------------------


def test_timeout_names_the_cli_timeout_and_writes_it_to_the_output(tmp_path, monkeypatch, capsys):
    _recording_tool(monkeypatch, raises=subprocess.TimeoutExpired(["codex"], 77))
    out = tmp_path / "response.md"

    code = _run(monkeypatch, "codex", _prompt(tmp_path), "--timeout", "77", "-o", out)

    assert code == 1
    captured = capsys.readouterr()
    assert captured.err == "Timeout: codex did not respond within 77s\n"
    assert captured.out == ""
    assert out.read_text() == "Timeout: codex did not respond within 77s"
    assert not (tmp_path / "response.md.repo-scope.json").exists()


def test_timeout_without_a_cli_timeout_names_the_tools_own_budget(tmp_path, monkeypatch, capsys):
    _recording_tool(monkeypatch, "gemini", raises=subprocess.TimeoutExpired(["gemini"], 1))

    code = _run(monkeypatch, "gemini", _prompt(tmp_path))

    assert code == 1
    assert capsys.readouterr().err == (
        f"Timeout: gemini did not respond within {consult_ai.TOOL_TIMEOUTS['gemini']}s\n"
    )


def test_process_error_reports_stderr_on_stderr_and_in_the_output(tmp_path, monkeypatch, capsys):
    _recording_tool(monkeypatch, raises=subprocess.CalledProcessError(1, ["codex"], stderr="boom"))
    out = tmp_path / "response.md"

    code = _run(monkeypatch, "codex", _prompt(tmp_path), "-o", out)

    assert code == 1
    assert capsys.readouterr().err == "Error calling codex: boom\n"
    assert out.read_text() == "Error calling codex: boom"


def test_process_error_with_no_streams_reports_the_error_itself(tmp_path, monkeypatch, capsys):
    error = subprocess.CalledProcessError(3, ["codex"])
    _recording_tool(monkeypatch, raises=error)

    code = _run(monkeypatch, "codex", _prompt(tmp_path))

    assert code == 1
    assert capsys.readouterr().err == f"Error calling codex: {error}\n"


def test_any_other_error_is_reported_plainly_and_written_to_the_output(tmp_path, monkeypatch, capsys):
    _recording_tool(monkeypatch, raises=RuntimeError("no answer"))
    out = tmp_path / "response.md"

    code = _run(monkeypatch, "codex", _prompt(tmp_path), "-o", out)

    assert code == 1
    captured = capsys.readouterr()
    assert captured.err == "Error: no answer\n"
    assert captured.out == ""
    assert out.read_text() == "Error: no answer"


@pytest.mark.parametrize(
    "make_error, message",
    [
        (lambda: subprocess.TimeoutExpired(["codex"], 5), "Timeout: codex did not respond within 5s"),
        (lambda: subprocess.CalledProcessError(1, ["codex"], stderr="boom"), "Error calling codex: boom"),
        (lambda: subprocess.CalledProcessError(1, ["codex"], output="bang"), "Error calling codex: bang"),
        (lambda: RuntimeError("no answer"), "Error: no answer"),
    ],
    ids=["timeout", "process-error", "process-error-on-stdout", "other-error"],
)
def test_a_failure_carrying_a_scope_audit_still_reports_it(tmp_path, monkeypatch, capsys, make_error, message):
    scope = {"scope": "requested", "root": "/somewhere", "audit": "observed", "outside_reads": ["../x"]}
    error = make_error()
    error.repo_scope = scope
    _recording_tool(monkeypatch, raises=error)

    # Without -o the audit follows the failure message on stderr ...
    code = _run(monkeypatch, "codex", _prompt(tmp_path), "--timeout", "5")
    assert code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        message + "\n" + "Repo read scope: " + json.dumps(scope, indent=2) + "\n"
    )

    # ... and with -o it is written beside the failure message.
    out = tmp_path / "response.md"
    code = _run(monkeypatch, "codex", _prompt(tmp_path), "--timeout", "5", "-o", out)
    assert code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == message + "\n"
    assert out.read_text() == message
    assert json.loads((tmp_path / "response.md.repo-scope.json").read_text()) == scope


# --- role mode ---------------------------------------------------------------


def _write_role_config(tmp_path, *, providers=None, role=None):
    config = tmp_path / "providers.json"
    config.write_text(json.dumps({
        "providers": providers or {
            "codex": {"type": "tool", "tool": "codex", "enabled": True},
            "gemini": {"type": "tool", "tool": "gemini", "enabled": True},
        },
        "roles": {"reviewer": role or {"required": ["codex"], "optional": ["gemini"]}},
    }))
    return config


def _role_argv(tmp_path, config, *extra):
    return (
        "--role", "reviewer", _prompt(tmp_path), "--config", config,
        "--output-dir", tmp_path / "out", "--min-bytes", "1", "--max-attempts", "1", *extra,
    )


def test_role_config_errors_are_each_printed_and_exit_one(tmp_path, monkeypatch, capsys):
    config = _write_role_config(
        tmp_path,
        providers={
            "codex": {"type": "tool", "tool": "not-a-tool", "enabled": True},
            "gemini": {"type": "tool", "tool": "nor-this", "enabled": True},
        },
    )
    calls = _recording_tool(monkeypatch)

    code = _run(monkeypatch, *_role_argv(tmp_path, config))

    assert code == 1
    lines = capsys.readouterr().err.splitlines()
    assert lines and all(line.startswith("Config error: ") for line in lines)
    assert sum("not-a-tool" in line for line in lines) == 1
    assert sum("nor-this" in line for line in lines) == 1
    assert calls == []
    assert not (tmp_path / "out").exists()


def test_role_missing_required_provider_message_names_role_and_provider(tmp_path, monkeypatch, capsys):
    config = _write_role_config(tmp_path, role={"required": ["codex", "gemini"], "optional": []})
    calls = _recording_tool(monkeypatch)

    code = _run(monkeypatch, *_role_argv(
        tmp_path, config, "--disable-provider", "codex", "--disable-provider", "gemini",
    ))

    assert code == 1
    assert capsys.readouterr().err == "Missing required providers for role reviewer: codex, gemini\n"
    assert calls == []


def test_role_reports_each_provider_outcome_and_the_failed_quorum(tmp_path, monkeypatch, capsys):
    config = _write_role_config(
        tmp_path,
        providers={
            "codex": {"type": "tool", "tool": "codex", "enabled": True},
            "claude": {"type": "tool", "tool": "claude", "enabled": True},
            "gemini": {"type": "tool", "tool": "gemini", "enabled": True},
        },
        role={"required": ["codex", "claude"], "optional": ["gemini"]},
    )
    _recording_tool(monkeypatch, "codex")
    _recording_tool(monkeypatch, "claude", raises=RuntimeError("claude broke"))
    _recording_tool(monkeypatch, "gemini", raises=RuntimeError("gemini broke"))

    code = _run(monkeypatch, *_role_argv(tmp_path, config))

    assert code == 1
    captured = capsys.readouterr()
    assert captured.out == f"OK: codex response written to {tmp_path / 'out' / 'reviewer-codex.md'}\n"
    err_lines = captured.err.splitlines()
    required = [line for line in err_lines if line.startswith("Error: required provider claude failed: ")]
    optional = [line for line in err_lines if line.startswith("Warning: optional provider gemini failed: ")]
    assert len(required) == 1 and "claude broke" in required[0]
    assert len(optional) == 1 and "gemini broke" in optional[0]
    assert err_lines[-1] == "Role reviewer quorum failed: claude"
    assert "claude broke" in (tmp_path / "out" / "reviewer-claude.error.md").read_text()
    assert "gemini broke" in (tmp_path / "out" / "reviewer-gemini.error.md").read_text()


def test_role_with_only_an_optional_failure_warns_and_succeeds(tmp_path, monkeypatch, capsys):
    config = _write_role_config(tmp_path)
    _recording_tool(monkeypatch, "codex")
    _recording_tool(monkeypatch, "gemini", raises=RuntimeError("gemini broke"))

    code = _run(monkeypatch, *_role_argv(tmp_path, config))

    assert code == 0
    captured = capsys.readouterr()
    assert captured.out == f"OK: codex response written to {tmp_path / 'out' / 'reviewer-codex.md'}\n"
    assert "Warning: optional provider gemini failed: " in captured.err
    assert "quorum failed" not in captured.err
    assert "gemini broke" in (tmp_path / "out" / "reviewer-gemini.error.md").read_text()


def test_role_threads_model_and_cwd_to_every_provider(tmp_path, monkeypatch):
    config = _write_role_config(
        tmp_path, role={"required": ["codex"], "optional": ["gemini"], "optional_timeout_seconds": 42},
    )
    required = _recording_tool(monkeypatch, "codex")
    optional = _recording_tool(monkeypatch, "gemini")
    events = _telemetry_log(tmp_path, monkeypatch)

    code = _run(monkeypatch, *_role_argv(
        tmp_path, config, "--model", "some-model", "--cwd", tmp_path, "--ticket", "42",
    ))

    assert code == 0
    # Only the optional provider's call is capped.
    shared = {"model": "some-model", "cwd": str(tmp_path)}
    assert required == [(PROMPT_TEXT, {**shared, "timeout": None})]
    assert optional == [(PROMPT_TEXT, {**shared, "timeout": 42})]
    assert sorted((event["provider"], event.get("ticket")) for event in events()) == [
        ("codex", "42"), ("gemini", "42"),
    ]


@pytest.mark.parametrize("limit", [1, 3])
def test_role_max_attempts_bounds_the_tries_of_a_required_provider(tmp_path, monkeypatch, limit):
    config = _write_role_config(tmp_path, role={"required": ["codex"], "optional": []})
    calls = _recording_tool(monkeypatch, raises=RuntimeError("codex broke"))

    code = _run(
        monkeypatch, "--role", "reviewer", _prompt(tmp_path), "--config", config,
        "--output-dir", tmp_path / "out", "--max-attempts", limit,
    )

    assert code == 1
    assert len(calls) == limit


@pytest.mark.parametrize("above_the_answer, expected", [(0, 0), (1, 1)], ids=["at-the-floor", "below-the-floor"])
def test_role_min_bytes_rejects_an_answer_below_the_floor(
    tmp_path, monkeypatch, capsys, above_the_answer, expected,
):
    config = _write_role_config(tmp_path, role={"required": ["codex"], "optional": []})
    _recording_tool(monkeypatch)

    code = _run(
        monkeypatch, "--role", "reviewer", _prompt(tmp_path), "--config", config,
        "--output-dir", tmp_path / "out", "--max-attempts", "1",
        "--min-bytes", len(ANSWER) + above_the_answer,
    )

    assert code == expected
    assert ("Role reviewer quorum failed: codex" in capsys.readouterr().err) == bool(expected)


def test_role_warns_when_it_sends_images_to_a_provider_that_cannot_take_them(tmp_path, monkeypatch, capsys):
    config = _write_role_config(
        tmp_path,
        providers={"codex": {"type": "tool", "tool": "codex", "enabled": True, "accepts_images": False}},
        role={"required": ["codex"], "optional": [], "sends_images": True},
    )
    _recording_tool(monkeypatch)

    code = _run(monkeypatch, *_role_argv(tmp_path, config))

    assert code == 0
    manifest = json.loads((tmp_path / "out" / "reviewer-manifest.json").read_text())
    findings = manifest["image_blindness"]["findings"]
    assert findings
    err = capsys.readouterr().err
    for finding in findings:
        assert err.count(f"Warning: {finding['message']}\n") == 1
