"""Definition hashes belong to their own Markdown item (chief-wiggum#467)."""

import pytest
import ratchet
from chief_wiggum.hashing import hash_epic_definitions, hash_markdown_defs


@pytest.mark.parametrize("neighbour_edit", ["backticks", "remove"])
@pytest.mark.parametrize(
    "own,neighbour",
    [
        (
            "26. **INV-asismap-014**: Keep the contract.\n"
            "    REQUIRES valid input.\n\n"
            "    ENSURES durable output.\n"
            "    - Nested detail remains binding.\n",
            "27. **INV-foundation-001**: Another contract.\n",
        ),
        (
            "- **INV-asismap-014**: Keep the contract.\n"
            "  ENSURES durable output.\n",
            "- **INV-foundation-001**: Another contract.\n",
        ),
        (
            "**INV-asismap-014**: Keep the contract.\n"
            "ENSURES durable output.\n\n",
            "**INV-foundation-001**: Another contract.\n",
        ),
        (
            "### INV-asismap-014\n\nKeep the contract.\n\n"
            "```text\n### An example, not a section boundary\n```\n\n"
            "#### Postconditions\n\nENSURES durable output.\n\n",
            "### **INV-foundation-001**: Another contract.\n",
        ),
    ],
    ids=["ordered-item", "bullet-item", "paragraph", "heading-section"],
)
def test_neighbour_edits_do_not_change_definition_hash(own, neighbour, neighbour_edit):
    before = hash_markdown_defs(own + neighbour)
    if neighbour_edit == "backticks":
        edited = neighbour.replace("**", "`")
    else:
        edited = ""
    # Even unlabelled prose after the neighbour belongs to a different item.
    after = hash_markdown_defs(own + edited + "\n## Closing notes\n\nUnrelated prose.\n")
    assert after["INV-asismap-014"] == before["INV-asismap-014"]
    # Boundaries must keep the contract's own continuation, including indented
    # paragraphs and a heading's subsections, rather than hash just its label.
    changed = hash_markdown_defs(
        (own + edited).replace("ENSURES durable output.", "ENSURES nothing.")
    )
    assert changed["INV-asismap-014"] != before["INV-asismap-014"]


def test_bold_to_backticks_after_reported_invariants_does_not_weaken_them(tmp_path):
    path = tmp_path / "invariants.md"
    original = (
        "26. **INV-asismap-014**: Keep the first statement.\n"
        "27. **INV-foundation-001**: Inherited first statement.\n"
        "28. **INV-foundation-004**: Inherited second statement.\n"
        "29. **INV-asismap-026**: Keep the second statement.\n"
        "30. **INV-foundation-005**: Inherited third statement.\n"
    )
    path.write_text(original)
    before = hash_epic_definitions(tmp_path)
    reformatted = "\n".join(
        line.replace("**", "`") if "INV-foundation-" in line else line
        for line in original.splitlines()
    )
    path.write_text(reformatted)
    after = hash_epic_definitions(tmp_path)
    own_ids = {"INV-asismap-014", "INV-asismap-026"}
    assert {cid: after[cid] for cid in own_ids} == {
        cid: before[cid] for cid in own_ids
    }
    # The ratchet must report the declarations that really disappeared only.
    findings = ratchet.violations(
        {"pass_set": [], "contract_hashes": after},
        {"pass_set": [], "contract_hashes": before},
    )
    assert findings["weakened_contracts"] == []
    assert set(findings["removed_contracts"]) == set(before) - own_ids


@pytest.mark.parametrize("continuation", [
    "  - Nested detail remains binding.\n",
    "Lazy continuation remains binding.\n",
], ids=["nested-item", "lazy-continuation"])
def test_item_body_changes_are_detected(continuation):
    text = "- **INV-own-001**: Keep output.\n" + continuation
    before = hash_markdown_defs(text)
    after = hash_markdown_defs(text.replace("remains binding", "is optional"))
    assert before["INV-own-001"] != after["INV-own-001"]
