"""Taste's pinned browser checks must measure every requested public page."""

from __future__ import annotations

import functools
import http.server
import importlib
import json
import os
import re
import shlex
import subprocess
import threading
import zlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WIDTHS = [1440, 768, 390]


@pytest.fixture
def taste(tmp_path, monkeypatch):
    module = importlib.import_module("check_taste")
    vendor = tmp_path / "vendor"
    scripts = vendor / "skills/taste-skill/scripts"
    scripts.mkdir(parents=True)
    for name in ("consistency", "perf"):
        (scripts / f"{name}.mjs").write_text("// checker fixture\n")
    subprocess.run(["git", "init", "-q", str(vendor)], check=True)
    subprocess.run(["git", "-C", str(vendor), "add", "."], check=True)
    subprocess.run(
        ["git", "-C", str(vendor), "-c", "user.name=Test", "-c",
         "user.email=test@example.invalid", "commit", "-qm", "fixture"], check=True,
    )
    pin = subprocess.check_output(["git", "-C", str(vendor), "rev-parse", "HEAD"], text=True).strip()
    monkeypatch.setattr(module, "PIN", pin)
    original_run = subprocess.run
    calls = []

    def run(cmd, **kwargs):
        if cmd[0] != "node":
            return original_run(cmd, **kwargs)
        calls.append(cmd)
        checker, url = Path(cmd[1]).stem, cmd[2]
        widths = ([int(x) for x in cmd[cmd.index("--widths") + 1].split(",")]
                  if checker == "consistency" else
                  [int(cmd[i + 1]) for i, x in enumerate(cmd) if x == "--w"])
        if "crash" in url and checker == "consistency":
            return subprocess.CompletedProcess(cmd, 2, "", "Chrome did not start")
        if "timeout" in url and checker == "consistency":
            raise subprocess.TimeoutExpired(cmd, 1, output=b"partial log", stderr=b"timed out")
        fail = "faulty" in url
        verdict = "FAIL" if fail else "WARN"
        if "incomplete" in url:
            widths = widths[:1]
        if checker == "consistency":
            payload = {"widths": [{"width": w, "screens": 1, "findings": [
                {"sev": verdict, "check": "off-grid", "msg": "button position"}]} for w in widths],
                "counts": {"FAIL": len(widths) if fail else 0, "WARN": 0 if fail else len(widths)}}
            report = Path(cmd[cmd.index("--out") + 1]) / "report.json"
        else:
            payload = {"partial": False, "results": [{"w": w, "rows": [
                {"verdict": verdict, "name": "image bytes", "value": "3072 KiB"}]} for w in widths]}
            report = Path(cmd[cmd.index("--json") + 1])
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text("invalid json" if "malformed" in url else json.dumps(payload))
        return subprocess.CompletedProcess(cmd, int(fail), "checker stdout", "checker stderr")

    monkeypatch.setattr(module, "run_checker", run)
    return module, vendor, calls


def invoke(taste, tmp_path, pages):
    module, vendor, _ = taste
    manifest = tmp_path / "pages.json"
    manifest.write_text(json.dumps(pages))
    output = tmp_path / "review"
    rc = module.main(["--pages", str(manifest), "--vendor-dir", str(vendor), "--output-dir", str(output)])
    return rc, json.loads((output / "summary.json").read_text()), output


def test_all_pages_both_checkers_three_widths_warn_reported(taste, tmp_path):
    pages = ["http://example.invalid/", "http://example.invalid/about"]
    rc, summary, output = invoke(taste, tmp_path, pages)
    assert rc == 0
    assert summary["outcome"] == "pass"
    assert summary["counts"] == {"FAIL": 0, "WARN": 12}
    calls = taste[2]
    assert {(Path(c[1]).stem, c[2]) for c in calls} == {
        (name, page) for name in ("consistency", "perf") for page in pages}
    for result in summary["checks"]:
        assert result["widths"] == WIDTHS
        assert (output / result["report"]).is_file()
        assert (output / result["stdout"]).read_text() == "checker stdout"
        assert (output / result["stderr"]).read_text() == "checker stderr"
    assert "WARN" in (output / "summary.md").read_text()
    assert "image bytes" in (output / "summary.md").read_text()
    assert "button position" in (output / "summary.md").read_text()


def test_fail_blocks_but_remaining_pages_and_checker_still_run(taste, tmp_path):
    rc, summary, _ = invoke(taste, tmp_path, ["http://example.invalid/faulty", "http://example.invalid/ok"])
    assert rc == 1
    assert summary["outcome"] == "findings"
    assert summary["counts"]["FAIL"] == 6
    assert len(taste[2]) == 4


@pytest.mark.parametrize("mode", ["crash", "timeout", "incomplete", "malformed"])
def test_broken_measurement_blocks_and_keeps_evidence(taste, tmp_path, mode):
    rc, summary, output = invoke(taste, tmp_path, [f"http://example.invalid/{mode}"])
    assert rc == 1
    assert summary["outcome"] == "error"
    assert len(taste[2]) == 2
    assert "ERROR" in (output / "summary.md").read_text()


@pytest.mark.parametrize("mode", ["wrong-pin", "dirty", "missing"])
def test_untrusted_vendor_cannot_run(taste, tmp_path, mode):
    module, vendor, calls = taste
    if mode == "wrong-pin":
        module.PIN = "0" * 40
    elif mode == "dirty":
        (vendor / "skills/taste-skill/scripts/perf.mjs").write_text("// modified\n")
    else:
        (vendor / "skills/taste-skill/scripts/perf.mjs").unlink()
    rc, summary, _ = invoke(taste, tmp_path, ["http://example.invalid/"])
    assert rc == 1
    assert summary["outcome"] == "error"
    assert not calls


def test_explicit_empty_page_inventory_is_inapplicable(taste, tmp_path):
    rc, summary, _ = invoke(taste, tmp_path, [])
    assert rc == 0
    assert summary["outcome"] == "inapplicable"
    assert not taste[2]


def test_workflows_require_taste_and_preserve_existing_walks():
    for workflow, directory in (("ux-review", "UX_TMP"), ("implement", "TICKET_TMP"), ("ship", "CW_TMP")):
        text = (ROOT / ".claude/commands" / f"{workflow}.md").read_text()
        # Require the invocation and blocking/reporting instructions in the same
        # section: unrelated mentions elsewhere must not satisfy this contract.
        sections = re.split(r"(?m)^(?=#{3,4} )", text)
        candidates = [s for s in sections if 'scripts/check_taste.py' in s]
        assert len(candidates) == 1
        section = candidates[0]
        blocks = re.findall(r"```bash\n(.*?)```", section, re.S)
        commands = [shlex.split(b.replace("\\\n", " ")) for b in blocks if 'scripts/check_taste.py' in b]
        assert len(commands) == 1
        command = commands[0]
        assert command[1] == '$CW_HOME/scripts/check_taste.py'
        assert command[command.index('--pages') + 1] == f'${directory}/public-pages.json'
        assert command[command.index('--output-dir') + 1] == f'${directory}/taste'
        assert all(str(width) in section for width in WIDTHS)
        assert re.search(r'FAIL[^\n]*\bblocks?\b', section)
        assert re.search(r'WARN[^\n]*reported', section)
        assert 'docs/taste-review.md' in section
        assert ('every public page' if workflow == 'ship' else 'changed public page') in section
        if workflow == 'implement':
            assert text.index(section) < text.index('**Skip the remaining screenshot phases**')
        portable = ROOT / "skills/chief-wiggum/references/workflows" / f"{workflow}.md"
        assert portable.read_text() == text
    assert 'Step 10: Browser-use validation' in (ROOT / '.claude/commands/implement.md').read_text()
    assert 'Drive the product as a user' in (ROOT / '.claude/commands/ux-review.md').read_text()


@pytest.mark.skipif(not os.environ.get("CW_TASTE_TEST_VENDOR"), reason="set CW_TASTE_TEST_VENDOR for real Chrome trial")
def test_planted_page_fails_real_pinned_checkers(tmp_path):
    """A real overflow button and a 3 MiB eager image must fail both tools."""
    import struct

    # Valid PNG, deliberately uncompressed: page weight is deterministic, no image packages.
    def chunk(kind, data):
        return struct.pack('!I', len(data)) + kind + data + struct.pack('!I', zlib.crc32(kind + data))

    raw = b''.join(b'\0' + os.urandom(1024 * 3) for _ in range(1024))
    png = (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('!2I5B', 1024, 1024, 8, 2, 0, 0, 0))
           + chunk(b'IDAT', zlib.compress(raw, level=0)) + chunk(b'IEND', b''))
    (tmp_path / 'heavy.png').write_bytes(png)
    (tmp_path / 'index.html').write_text('''<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Test tools for reviewers</title>
<style>body{margin:0;font:18px sans-serif;color:#111;background:#fff}main{margin:40px}
button{position:relative;left:1700px;padding:20px}img{width:256px;height:256px}</style>
<main><h1>Test tools for reviewers</h1><p>Three sizes, one check.</p>
<button>Read the guide</button><img src="heavy.png" width="1024" height="1024" alt="Test texture"></main></html>''')
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(tmp_path))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    pages = tmp_path / 'pages.json'
    pages.write_text(json.dumps([f'http://127.0.0.1:{server.server_port}/']))
    output = tmp_path / 'review'
    try:
        proc = subprocess.run([
            os.sys.executable, str(ROOT / 'scripts/check_taste.py'), '--pages', str(pages),
            '--vendor-dir', os.environ['CW_TASTE_TEST_VENDOR'], '--output-dir', str(output),
        ], capture_output=True, text=True, timeout=900)
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
    assert (output / 'summary.json').exists(), proc.stdout + proc.stderr
    summary = json.loads((output / 'summary.json').read_text())
    assert proc.returncode == 1
    assert summary['outcome'] == 'findings', summary
    assert {x['checker'] for x in summary['checks']} == {'consistency', 'perf'}
    for result in summary['checks']:
        assert result['widths'] == WIDTHS
        assert result['counts']['FAIL'] > 0
    consistency = json.loads((output / summary['checks'][0]['report']).read_text())
    assert all(any(f['sev'] == 'FAIL' and f['check'] in {'off-grid', 'off-viewport'}
                   for f in width['findings']) for width in consistency['widths'])
    perf = json.loads((output / summary['checks'][1]['report']).read_text())
    assert all(any(r['verdict'] == 'FAIL' and 'image' in r['name'] for r in width['rows'])
               for width in perf['results'])
