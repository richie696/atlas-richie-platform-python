"""Load local deployment definitions and resolve explicitly supplied callbacks."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from atlas_richie.statemachine_core import (
    State,
    StateContext,
    StateMachineModel,
    StateType,
    Transition,
)


class DefinitionError(ValueError):
    """The selected file cannot be converted into a state machine definition."""


def _unique_mapping(pairs: list[tuple[Any, Any]]) -> dict:
    result = {}
    for key, value in pairs:
        if not isinstance(key, str):
            raise DefinitionError("definition object keys must be strings")
        if key in result:
            raise DefinitionError(f"duplicate definition key: {key!r}")
        result[key] = value
    return result


def _read(path: Path) -> Any:
    suffix = path.suffix.lower()
    if suffix == ".json":
        with path.open(encoding="utf-8") as source:
            return json.load(source, object_pairs_hook=_unique_mapping)
    if suffix in (".yaml", ".yml"):
        from ._yaml import load_yaml

        return load_yaml(path.read_text(encoding="utf-8"))
    raise DefinitionError(f"unsupported state machine definition format: {suffix!r}")


def _fields(value: Any, *, required: set[str], optional: set[str], label: str) -> dict:
    if not isinstance(value, dict):
        raise DefinitionError(f"{label} must be an object")
    missing = required.difference(value)
    unknown = set(value).difference(required, optional)
    if missing:
        raise DefinitionError(f"{label} is missing fields: {sorted(missing)}")
    if unknown:
        raise DefinitionError(f"{label} has unknown fields: {sorted(unknown)}")
    return value


def _name(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise DefinitionError(f"{label} must be a nonempty string")
    return value


def _description(fields: dict) -> str | None:
    description = fields.get("description")
    if description is not None and not isinstance(description, str):
        raise DefinitionError("description must be a string")
    return description


def _callback[T](name: Any, callbacks: Mapping[str, T], label: str) -> T | None:
    if name is None:
        return None
    callback_name = _name(name, label)
    callback = callbacks.get(callback_name)
    if not callable(callback):
        raise DefinitionError(f"unknown {label}: {callback_name!r}")
    return callback


def _states(items: Any) -> dict[str, State]:
    if not isinstance(items, list) or not items:
        raise DefinitionError("states must be a nonempty list")
    states: dict[str, State] = {}
    for item in items:
        fields = _fields(
            item, required={"name"}, optional={"description", "type"}, label="state"
        )
        name = _name(fields["name"], "state name")
        if name in states:
            raise DefinitionError(f"duplicate state: {name!r}")
        try:
            state_type = StateType(fields.get("type", StateType.NORMAL))
        except ValueError:
            raise DefinitionError(f"unknown state type for {name!r}") from None
        states[name] = State(name, _description(fields), state_type)
    return states


def _transitions(
    items: Any,
    states: Mapping[str, State],
    conditions: Mapping[str, Callable[[StateContext], bool]],
    actions: Mapping[str, Callable[[StateContext], None]],
) -> list[Transition]:
    if not isinstance(items, list):
        raise DefinitionError("transitions must be a list")
    transitions = []
    names = set()
    for item in items:
        fields = _fields(
            item,
            required={"name", "from_state", "to_state", "event"},
            optional={"condition", "action", "priority", "attributes", "description"},
            label="transition",
        )
        name = _name(fields["name"], "transition name")
        if name in names:
            raise DefinitionError(f"duplicate transition: {name!r}")
        names.add(name)
        source = fields["from_state"]
        target = _name(fields["to_state"], "to_state")
        if source is not None and _name(source, "from_state") not in states:
            raise DefinitionError(f"unknown source state in {name!r}")
        if target not in states:
            raise DefinitionError(f"unknown target state in {name!r}")
        priority = fields.get("priority", 0)
        attributes = fields.get("attributes", {})
        if type(priority) is not int or not isinstance(attributes, dict):
            raise DefinitionError(
                "transition priority must be an integer and attributes an object"
            )
        transitions.append(
            Transition(
                name=name,
                from_state=source,
                to_state=target,
                event=_name(fields["event"], "event"),
                description=_description(fields),
                condition=_callback(fields.get("condition"), conditions, "condition"),
                action=_callback(fields.get("action"), actions, "action"),
                priority=priority,
                attributes=attributes,
            )
        )
    return transitions


def load_definition(
    path: str | Path,
    *,
    conditions: Mapping[str, Callable[[StateContext], bool]] | None = None,
    actions: Mapping[str, Callable[[StateContext], None]] | None = None,
) -> StateMachineModel:
    """Load a file and validate the full graph before the caller registers it."""
    try:
        definition = _read(Path(path))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise DefinitionError("could not read state machine definition") from error
    fields = _fields(
        definition,
        required={"name", "initial_state", "states", "transitions"},
        optional={"description", "version"},
        label="state machine",
    )
    states = _states(fields["states"])
    initial = _name(fields["initial_state"], "initial_state")
    if initial not in states:
        raise DefinitionError("initial_state must refer to a declared state")
    return StateMachineModel(
        name=_name(fields["name"], "state machine name"),
        initial_state=initial,
        description=_description(fields),
        states=list(states.values()),
        transitions=_transitions(
            fields["transitions"], states, conditions or {}, actions or {}
        ),
        version=_name(fields.get("version", "1.0.0"), "version"),
    )


__all__ = ["DefinitionError", "load_definition"]
