"""Credit preflight through the public consult entry points (issue #481)."""

import io
import json
import sys
import urllib.error

import consult_ai
import pytest

KEY = "synthetic-credit-test-secret"
PROMPT = "Review correctness and error handling in this proposed change. " * 8
CREDITS_URL = "https://openrouter.ai/api/v1/credits"
TOP_UP = "https://openrouter.ai/settings/credits"
ANSWER = "A substantive model response for the credit preflight tests."


def stub_endpoint(monkeypatch, *, credits=None, credit_error=None, chat_error=None):
    # Shape from the published API reference; amounts vary to exercise boundaries:
    # https://openrouter.ai/docs/api/api-reference/credits/get-remaining-credits
    if credits is None:
        credits = {"data": {"total_credits": 100.5, "total_usage": 25.75}}
    requests = []

    class Response:
        def __init__(self, payload):
            self.payload = payload

        def read(self):
            return json.dumps(self.payload).encode()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def urlopen(request, timeout=None):
        requests.append(request)
        assert request.get_header("Authorization") == f"Bearer {KEY}"
        assert timeout is not None and 0 < timeout <= 300
        if request.full_url == CREDITS_URL:
            assert request.get_method() == "GET"
            assert request.data is None
            if credit_error:
                raise credit_error
            return Response(credits)
        assert request.full_url == "https://openrouter.ai/api/v1/chat/completions"
        if isinstance(chat_error, Exception):
            raise chat_error
        if chat_error:
            return Response(chat_error)
        return Response({"choices": [{"message": {"content": ANSWER}}]})

    monkeypatch.setattr(consult_ai, "get_secret", lambda name: KEY)
    monkeypatch.setattr(consult_ai.urllib.request, "urlopen", urlopen)
    return requests


def run_single(tmp_path, monkeypatch):
    prompt = tmp_path / "prompt.md"
    prompt.write_text(PROMPT)
    output = tmp_path / "result.md"
    monkeypatch.setattr(sys, "argv", [
        "consult_ai.py", "openrouter", str(prompt), "--model", "example/model",
        "-o", str(output),
    ])
    try:
        consult_ai.main()
    except SystemExit as exc:
        return exc.code, output.read_text()
    return 0, output.read_text()


@pytest.mark.parametrize("remaining", [0, -0.08])
def test_spent_credit_blocks_even_a_model_that_would_answer_200(
    tmp_path, monkeypatch, capsys, remaining,
):
    requests = stub_endpoint(monkeypatch, credits={
        "data": {"total_credits": 10, "total_usage": 10 - remaining},
    })
    exit_code, result = run_single(tmp_path, monkeypatch)
    assert exit_code == 1
    assert "no_credit" in result and "no credit" in result.lower()
    assert TOP_UP in result
    assert [r.full_url for r in requests] == [CREDITS_URL]
    captured = capsys.readouterr()
    assert "no credit" in captured.err.lower()
    assert KEY not in result + captured.out + captured.err


@pytest.mark.parametrize("remaining,warns", [(0.25, True), (1, False), (5, False)])
def test_positive_credit_reports_remaining_and_warns_below_one_dollar(
    tmp_path, monkeypatch, capsys, remaining, warns,
):
    requests = stub_endpoint(monkeypatch, credits={
        "data": {"total_credits": 10, "total_usage": 10 - remaining},
    })
    exit_code, result = run_single(tmp_path, monkeypatch)
    assert exit_code == 0 and result == ANSWER
    assert [r.full_url for r in requests] == [CREDITS_URL, consult_ai.OPENROUTER_URL]
    captured = capsys.readouterr()
    assert f"USD {remaining:.2f}" in captured.err
    assert ("WARNING" in captured.err) is warns
    assert (TOP_UP in captured.err) is warns
    assert KEY not in result + captured.out + captured.err


def http_error(code):
    return urllib.error.HTTPError(
        consult_ai.OPENROUTER_URL, code, "error", {},
        io.BytesIO(json.dumps({"error": {"message": f"upstream {KEY}"}}).encode()),
    )


@pytest.mark.parametrize("stage,error,category", [
    ("credits", urllib.error.URLError(KEY), "unreachable"),
    ("credits", TimeoutError(KEY), "unreachable"),
    ("credits", http_error(403), "credit_check_error"),
    ("chat", urllib.error.URLError(KEY), "unreachable"),
    ("chat", TimeoutError(KEY), "unreachable"),
    ("chat", http_error(402), "no_credit"),
    ("chat", http_error(500), "model_error"),
    ("chat", {"error": {"code": 402, "message": KEY}}, "no_credit"),
    ("chat", {"error": {"code": 500, "message": KEY}}, "model_error"),
])
def test_result_distinguishes_failures_without_echoing_the_key(
    tmp_path, monkeypatch, capsys, stage, error, category,
):
    requests = stub_endpoint(monkeypatch, **{
        "credit_error" if stage == "credits" else "chat_error": error,
    })
    exit_code, result = run_single(tmp_path, monkeypatch)
    assert exit_code == 1
    assert f"[{category}]" in result
    if stage == "credits":
        assert [r.full_url for r in requests] == [CREDITS_URL]
    captured = capsys.readouterr()
    assert KEY not in result + captured.out + captured.err


@pytest.mark.parametrize("data", [
    {}, {"total_credits": 10}, {"total_credits": True, "total_usage": 0},
    {"total_credits": "NaN", "total_usage": 0},
    {"total_credits": 10, "total_usage": None},
])
def test_invalid_credit_response_cannot_authorize_a_consult(tmp_path, monkeypatch, data):
    requests = stub_endpoint(monkeypatch, credits={"data": data})
    exit_code, result = run_single(tmp_path, monkeypatch)
    assert exit_code == 1 and "[credit_check_error]" in result
    assert [r.full_url for r in requests] == [CREDITS_URL]


@pytest.mark.parametrize("stage", ["credits", "chat"])
def test_classified_connectivity_timeout_keeps_reduced_retry_budget(monkeypatch, stage):
    from providers import classify_failure

    stub_endpoint(monkeypatch, **{
        "credit_error" if stage == "credits" else "chat_error": TimeoutError(KEY),
    })
    with pytest.raises(RuntimeError, match="unreachable") as exc:
        consult_ai.consult_openrouter(PROMPT, model="example/model")
    assert classify_failure(exc.value) == "timeout"


@pytest.mark.parametrize("stage", ["credits", "chat"])
def test_wrapped_socket_timeout_keeps_retry_classification_and_redacts_key(monkeypatch, stage):
    from providers import classify_failure

    stub_endpoint(monkeypatch, **{
        "credit_error" if stage == "credits" else "chat_error":
            urllib.error.URLError(TimeoutError(f"timed out: {KEY}")),
    })
    with pytest.raises(RuntimeError, match="unreachable") as exc:
        consult_ai.consult_openrouter(PROMPT, model="example/model")
    assert classify_failure(exc.value) == "timeout"
    assert KEY not in str(exc.value)


def test_role_with_positive_credit_executes_required_and_optional_openrouter_providers(
    tmp_path, monkeypatch,
):
    requests = stub_endpoint(monkeypatch)
    config = tmp_path / "providers.json"
    config.write_text(json.dumps({
        "providers": {
            "first": {"type": "tool", "tool": "openrouter", "model": "example/first"},
            "second": {"type": "tool", "tool": "openrouter", "model": "example/second"},
        },
        "roles": {"reviewer": {"required": ["first"], "optional": ["second"]}},
    }))
    prompt = tmp_path / "prompt.md"
    prompt.write_text(PROMPT)
    output = tmp_path / "reviews"
    monkeypatch.setattr(sys, "argv", [
        "consult_ai.py", "--role", "reviewer", str(prompt), "--config", str(config),
        "--output-dir", str(output),
    ])

    consult_ai.main()

    manifest = json.loads((output / "reviewer-manifest.json").read_text())
    assert manifest["ok"] is True
    assert {result["name"] for result in manifest["results"]} == {"first", "second"}
    for result in manifest["results"]:
        assert result["status"] == "ok" and result["attempts"] == 1
        assert (output / f"reviewer-{result['name']}.md").read_text() == ANSWER
    assert {
        json.loads(request.data)["model"]
        for request in requests if request.full_url == consult_ai.OPENROUTER_URL
    } == {"example/first", "example/second"}


@pytest.mark.parametrize("required", [True, False])
def test_role_marks_all_openrouter_providers_unavailable_before_execution(
    tmp_path, monkeypatch, required,
):
    requests = stub_endpoint(monkeypatch, credits={
        "data": {"total_credits": 10, "total_usage": 10.08},
    })
    config = tmp_path / "providers.json"
    config.write_text(json.dumps({
        "providers": {
            "first": {"type": "tool", "tool": "openrouter", "model": "example/first"},
            "second": {"type": "tool", "tool": "openrouter", "model": "example/second"},
            "local": {"type": "tool", "tool": "codex"},
        },
        "roles": {"reviewer": {
            "required": ["first", "second"] if required else ["local"],
            "optional": ["local"] if required else ["first", "second"],
        }},
    }))
    prompt = tmp_path / "prompt.md"
    prompt.write_text(PROMPT)
    output = tmp_path / "reviews"

    def local(*args, **kwargs):
        # The shared check has finished before even the unrelated provider starts.
        assert [r.full_url for r in requests] == [CREDITS_URL]
        return ANSWER, consult_ai.Usage()

    monkeypatch.setitem(consult_ai.TOOLS, "codex", local)
    monkeypatch.setattr(sys, "argv", [
        "consult_ai.py", "--role", "reviewer", str(prompt), "--config", str(config),
        "--output-dir", str(output),
    ])
    if required:
        with pytest.raises(SystemExit) as exc:
            consult_ai.main()
        assert exc.value.code == 1
    else:
        consult_ai.main()
    manifest = json.loads((output / "reviewer-manifest.json").read_text())
    assert manifest["ok"] is not required
    for result in manifest["results"]:
        if result["name"] in {"first", "second"}:
            assert result["status"] == "failed" and result["attempts"] == 0
            assert "[no_credit]" in result["error"]
            assert "no credit" in (output / f"reviewer-{result['name']}.error.md").read_text()
    assert [r.full_url for r in requests] == [CREDITS_URL]
