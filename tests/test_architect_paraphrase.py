"""The architect prompts are executable workflow instructions: review starts
with understanding, and synthesis reports misunderstandings as findings.
"""

import re
from pathlib import Path

import pytest

COMMAND = Path(__file__).resolve().parents[1] / ".claude" / "commands" / "architect.md"


def _section(heading: str) -> str:
    text = COMMAND.read_text()
    start = text.index(heading)
    end = re.search(r"^#{3,4} ", text[start + len(heading):], re.MULTILINE)
    section = text[start:start + len(heading) + end.start()] if end else text[start:]
    return " ".join(section.lower().split())


@pytest.mark.parametrize("heading", [
    "### Step 3: Multi-AI architectural consultation",
    "#### 5b. Multi-AI validation",
], ids=["architecture_critic", "reviewer"])
def test_quorum_prompt_requires_understanding_before_findings(heading):
    section = _section(heading)
    # Check the output instruction in each quorum's own shared prompt, rather
    # than a mention elsewhere that reviewers would never receive.
    assert re.search(r"before (?:any )?findings[^\n]*2(?: to |[–-])5 sentence", section)
    assert "paraphrase" in section
    assert "what the artefact proposes" in section
    assert "how the existing system works as it describes it" in section
    assert "https://github.com/google/elephant-goldfish-model" in COMMAND.read_text()


@pytest.mark.parametrize("heading", [
    "### Step 4: Synthesise into architectural artifacts",
    "#### 5b. Multi-AI validation",
], ids=["consultation_synthesis", "validation_reconciliation"])
def test_reconciliation_reports_paraphrase_mismatches_as_findings(heading):
    section = _section(heading)
    assert re.search(r"compare[^\n]*paraphrases?[^\n]*(?:intent|intended)", section)
    assert re.search(r"mismatches?[^\n]*findings", section)
    # Reviewers must not paper over a disconnected design by silently adding
    # assumptions on its behalf.
    assert "unstated assumptions" in section
