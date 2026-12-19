"""Defaults and recorded decisions survive validation and generated views (#470)."""

import ast
import copy
import json
import re

import formal_models as fm
import pytest
import render_models as rm

VALUES = [86400, 0, False, "", None, [], {}, {"text": "a|b`\n雪", "items": [True, None]}]
DECISION = {"type": "decision", "ref": "adr.md#ADR-18", "description": "Recorded limit"}


def contracts():
    return {
        "derived_from": [DECISION],
        "entities": [{
            "name": "Policy",
            "derived_from": [DECISION],
            "fields": [
                {"name": f"value_{i}", "type": "json", "default": copy.deepcopy(value)}
                for i, value in enumerate(VALUES)
            ] + [{"name": "unspecified", "type": "string"}],
            "operations": [{
                "name": "Check Policy", "method": "POST", "path": "/policies",
                "derived_from": [DECISION],
                "preconditions": [{
                    "description": "uses recorded default",
                    "expression": 'request["limit"] == FIELD_DEFAULTS["Policy"]["value_0"]',
                    "derived_from": [DECISION],
                }],
                "postconditions": [{"description": "checked", "expression": "True", "derived_from": [DECISION]}],
            }],
            "invariants": [{"description": "stable", "derived_from": [DECISION]}],
        }],
    }


def expected_decisions():
    return {path: [DECISION] for path in (
        "", "/entities/0", "/entities/0/operations/0",
        "/entities/0/operations/0/preconditions/0",
        "/entities/0/operations/0/postconditions/0", "/entities/0/invariants/0",
    )}


@pytest.mark.parametrize("value", VALUES)
def test_field_accepts_any_json_default(value):
    model = {"entities": [{"name": "Policy", "fields": [
        {"name": "limit", "type": "json", "default": value},
    ]}]}
    assert fm.validate(model) == []
    model["entities"][0]["fields"][0]["typo"] = True
    assert fm.validate(model), "Unknown field properties must still be rejected"


@pytest.mark.parametrize("scope", ["root", "entity", "field", "operation", "pre", "post", "invariant"])
def test_recorded_decision_is_valid_provenance(scope):
    model = contracts()
    entity = model["entities"][0]
    op = entity["operations"][0]
    target = {"root": model, "entity": entity, "field": entity["fields"][0],
              "operation": op, "pre": op["preconditions"][0],
              "post": op["postconditions"][0], "invariant": entity["invariants"][0]}[scope]
    # Isolate provenance acceptance from the separate default extension.
    for field in entity["fields"]:
        field.pop("default", None)
    for node in (model, entity, op, op["preconditions"][0], op["postconditions"][0], entity["invariants"][0]):
        node.pop("derived_from", None)
    target["derived_from"] = [DECISION]
    assert fm.validate(model) == []
    target["derived_from"] = [{"type": "decison", "ref": "adr.md"}]
    assert fm.validate(model), "The provenance enum must remain closed"


def test_human_view_shows_defaults_and_decision_locations():
    text = rm.render_contracts_human(contracts())
    assert "Default" in text
    assert "86400" in text
    for literal in ("false", "null", '""', "[]", "{}"):
        assert literal in text
    # JSON containing a pipe must not introduce extra table columns.
    row = next(line for line in text.splitlines() if "| value_7 |" in line)
    assert len(row.split("|")) == 8
    assert "Recorded Decisions" in text
    for path in expected_decisions():
        assert f"- `{path}`:" in text
    assert DECISION["ref"] in text


@pytest.mark.parametrize("generate", [fm.generate_deal_decorators, fm.generate_guards_python])
def test_python_generators_expose_defaults_and_decision_sources(generate):
    model = contracts()
    # Arbitrary default JSON is data, even if it contains provenance-shaped keys.
    model["entities"][0]["fields"][7]["default"]["derived_from"] = [DECISION]
    code = generate(model)
    tree = ast.parse(code)
    constants = {node.targets[0].id: ast.literal_eval(node.value)
                 for node in tree.body if isinstance(node, ast.Assign)}
    assert constants.get("FIELD_DEFAULTS") == {
        "Policy": {f"value_{i}": field["default"]
                   for i, field in enumerate(model["entities"][0]["fields"][:-1])},
    }
    assert constants.get("DECISION_SOURCES") == expected_decisions()


def test_generated_guard_can_check_the_declared_default():
    model = contracts()
    model["entities"][0]["operations"][0].pop("postconditions")
    namespace = {"HTTPError": ValueError}
    exec(fm.generate_guards_python(model), namespace)
    namespace["check_policy"]({"limit": 86400})
    with pytest.raises(ValueError):
        namespace["check_policy"]({"limit": 5})


def test_go_template_preserves_json_defaults_and_decisions():
    code = fm.generate_guards_go(contracts())
    def constant(name):
        match = re.search(rf"^const {name} = (.+)$", code, re.MULTILINE)
        assert match, f"Missing {name}"
        return json.loads(json.loads(match[1]))
    assert constant("FieldDefaultsJSON") == {"Policy": {f"value_{i}": value for i, value in enumerate(VALUES)}}
    assert constant("DecisionSourcesJSON") == expected_decisions()


def test_assertion_templates_include_default_checks_and_decision_sources(tmp_path):
    rm.render_test_view(contracts(), tmp_path, "contracts")
    text = (tmp_path / "contract-assertions.md").read_text()
    for i, value in enumerate(VALUES):
        assert f"Policy.value_{i}" in text
        assert json.dumps(value, ensure_ascii=False).replace("|", "&#124;").replace("`", "&#96;") in text
    assert "unspecified" not in text
    assert DECISION["ref"] in text
    assert "/entities/0/operations/0/preconditions/0" in text


def test_render_all_accepts_defaults_and_field_decision(tmp_path):
    model = contracts()
    model["entities"][0]["fields"][0]["derived_from"] = [DECISION]
    path = tmp_path / "contracts.json"
    path.write_text(json.dumps(model))
    out = tmp_path / "generated"
    files = rm.render_model(path, "all", out)
    assert {p.name for p in out.iterdir()} == {
        "contracts.md", "contracts_deal.py", "guards.py", "guards.go", "contract-assertions.md",
    }
    assert len(files) == 5
    for filename in ("contracts.md", "contracts_deal.py", "guards.py", "guards.go", "contract-assertions.md"):
        text = (out / filename).read_text()
        assert "86400" in text
        assert DECISION["ref"] in text
        assert "/entities/0/fields/0" in text
