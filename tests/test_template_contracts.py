"""Public template names and ID grammars agree with their consumers (#347)."""

import json
import re
from pathlib import Path

import check_traceability
import formal_models
from chief_wiggum.trace_ids import ID_KINDS, ID_RE

FM = Path(__file__).resolve().parents[1] / "templates" / "formal-models"


def test_tim_registry_name_and_default_consumer():
    registry = FM / "tim-registry.json"
    assert registry.is_file()
    assert not (FM / "tim-schema.json").exists()
    assert "$schema" not in json.loads(registry.read_text())
    assert check_traceability.load_schema() == json.loads(registry.read_text())
    assert check_traceability.DEFAULT_SCHEMA == registry


def test_gap_schema_name_and_validation():
    schema = FM / "gap-classification-schema.json"
    assert schema.is_file()
    assert not (FM / "gap-classification.json").exists()
    assert formal_models.SCHEMAS["gap"] == schema
    assert json.loads(schema.read_text())["$id"].endswith(schema.name)
    assert formal_models.validate({"model_source": "model.json", "gaps": []}, "gap") == []
    assert formal_models.validate({"model_source": "model.json", "gaps": "not an array"}, "gap")


def test_tim_id_grammar_agrees_with_schemas_and_scanner():
    # Use the current default so this catches the grammar defect before rename.
    pattern = check_traceability.load_schema()["id_pattern"]
    for kind in ID_KINDS:
        for slug in ("order", "Order", "ORDer-2", "2", "", "_order"):
            for suffix in ("001", "01", "001x"):
                identifier = f"{kind}-{slug}-{suffix}"
                assert bool(re.fullmatch(pattern, identifier)) == bool(ID_RE.fullmatch(identifier)), identifier
    for name, definition, kind in (
        ("architecture-schema.json", "node", "ARC"),
        ("architecture-schema.json", "edge", "EDG"),
        ("architecture-schema.json", "asm_ref", "ASM"),
        ("system-contracts-schema.json", "asm_ref", "ASM"),
        ("system-contracts-schema.json", "node", "BUD"),
    ):
        schema = json.loads((FM / name).read_text())
        other = schema["$defs"][definition]["properties"]["id"]["pattern"]
        for identifier in (f"{kind}-Order-001", f"{kind}-order-001", f"{kind}-_order-001"):
            assert bool(re.fullmatch(pattern, identifier)) == bool(re.fullmatch(other, identifier)), identifier
