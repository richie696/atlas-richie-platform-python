import json

import pytest
from atlas_richie.statemachine_config import DefinitionError, load_definition
from atlas_richie.statemachine_core import StateMachineEngine


@pytest.fixture
def definition():
    return {
        "name": "approvals",
        "initial_state": "pending",
        "states": [{"name": "pending"}, {"name": "approved", "type": "FINAL"}],
        "transitions": [
            {
                "name": "approve",
                "from_state": "pending",
                "to_state": "approved",
                "event": "approved",
                "condition": "allowed",
                "action": "record",
                "priority": 2,
            }
        ],
    }


@pytest.mark.parametrize("suffix", ["json", "yaml", "yml"])
def test_file_loads_through_normal_engine_entry(tmp_path, definition, suffix):
    data = (
        json.dumps(definition)
        if suffix == "json"
        else pytest.importorskip("yaml").safe_dump(definition)
    )
    path = tmp_path / f"approvals.{suffix}"
    path.write_text(data, encoding="utf-8")
    applied = []
    model = load_definition(
        path,
        conditions={"allowed": lambda ctx: ctx.get_attribute("approver") == "owner"},
        actions={"record": lambda ctx: applied.append(ctx.current_state)},
    )
    engine = StateMachineEngine()
    engine.register(model)

    engine.fire("approvals", "approved", 101, {"approver": "visitor"})
    assert engine.get_current_state("approvals", 101) == "pending"
    engine.fire("approvals", "approved", 101, {"approver": "owner"})
    assert engine.get_current_state("approvals", 101) == "approved"
    assert applied == ["pending"]


def test_undeclared_callback_rejects_definition(tmp_path, definition):
    path = tmp_path / "approvals.json"
    definition["transitions"][0]["condition"] = "unregistered.condition"
    path.write_text(json.dumps(definition), encoding="utf-8")
    with pytest.raises(DefinitionError, match="unknown condition"):
        load_definition(path)


@pytest.mark.parametrize(
    ("field", "value", "error"),
    [
        ("from_state", "other", "unknown source"),
        ("to_state", "other", "unknown target"),
        ("priority", True, "priority must be an integer"),
        ("typo", "ignored", "unknown fields"),
    ],
)
def test_invalid_transition_rejects_definition(
    tmp_path, definition, field, value, error
):
    path = tmp_path / "invalid.json"
    definition["transitions"][0][field] = value
    path.write_text(json.dumps(definition), encoding="utf-8")
    with pytest.raises(DefinitionError, match=error):
        load_definition(path)


@pytest.mark.parametrize(
    ("suffix", "source"),
    [
        ("json", '{"name": "first", "name": "second"}'),
        ("yaml", "name: first\nname: second\n"),
    ],
)
def test_duplicate_mapping_keys_rejected(tmp_path, suffix, source):
    if suffix == "yaml":
        pytest.importorskip("yaml")
    path = tmp_path / f"duplicate.{suffix}"
    path.write_text(source, encoding="utf-8")
    with pytest.raises(DefinitionError, match="duplicate definition key"):
        load_definition(path)
