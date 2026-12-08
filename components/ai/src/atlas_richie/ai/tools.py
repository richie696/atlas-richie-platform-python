"""Allowlisted local tool callbacks for OpenAI-compatible chat completions."""

import json
import re
from dataclasses import dataclass
from typing import Callable, Mapping, Sequence

from jsonschema import Draft202012Validator
from referencing import Registry

from .endpoint import ModelProtocolError


class ToolExecutionError(RuntimeError):
    """A tool was refused, exceeded the request budget, or failed while executing."""


def _local_references(value):
    if isinstance(value, dict):
        for key, child in value.items():
            if key in {"$ref", "$dynamicRef", "$recursiveRef"} and isinstance(child, str) and not child.startswith("#"):
                raise ValueError("tool schemas only allow fragment references")
            _local_references(child)
    elif isinstance(value, list):
        for child in value:
            _local_references(child)


@dataclass(frozen=True, slots=True)
class ToolCallback:
    name: str
    description: str
    parameters: Mapping
    callback: Callable[[dict], object]


class _RegisteredTool:
    def __init__(self, tool):
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", tool.name) or not callable(tool.callback):
            raise ValueError("invalid tool name or callback")
        self.name, self.description, self.callback = tool.name, tool.description, tool.callback
        self.schema = json.dumps(dict(tool.parameters), allow_nan=False)
        schema = json.loads(self.schema)
        if schema.get("type") != "object":
            raise ValueError("tool parameters must describe an object")
        _local_references(schema)
        Draft202012Validator.check_schema(schema)
        self.validator = Draft202012Validator(schema, registry=Registry())

    def spec(self):
        return {"type": "function", "function": {"name": self.name, "description": self.description,
                                                  "parameters": json.loads(self.schema)}}

    def definition(self):
        return ToolCallback(self.name, self.description, json.loads(self.schema), self.callback)


class ToolRegistry:
    def __init__(self, tools: Sequence[ToolCallback] = (), *, max_rounds=8, max_calls=32):
        if type(max_rounds) is not int or type(max_calls) is not int or min(max_rounds, max_calls) < 1:
            raise ValueError("tool limits must be positive integers")
        self._tools = {}
        self._max_rounds, self._max_calls = max_rounds, max_calls
        for tool in tools:
            if tool.name not in self._tools:
                self._tools[tool.name] = _RegisteredTool(tool)

    @property
    def registered_names(self) -> tuple[str, ...]:
        return tuple(self._tools)

    def _select(self, names):
        if isinstance(names, str):
            raise ValueError("tool_names must be a sequence of tool names")
        return {name: self._tools[name] for name in (names or ()) if name in self._tools}

    def resolve(self, names) -> tuple[ToolCallback, ...]:
        return tuple(tool.definition() for tool in self._select(names).values())

    def conversation(self, names):
        allowed = self._select(names)
        return ToolConversation(allowed, self._max_rounds, self._max_calls) if allowed else None


class ToolConversation:
    def __init__(self, allowed, max_rounds, max_calls):
        self.allowed, self.max_rounds, self.max_calls = allowed, max_rounds, max_calls
        self.started = False
        self._results = {}
        self._rounds = self._calls = 0

    def _payload(self, body):
        return {**body, "messages": list(body["messages"]), "tools": [tool.spec() for tool in self.allowed.values()]}

    def _run(self, body, calls, content):
        if not isinstance(calls, list) or not calls:
            raise ModelProtocolError("invalid tool call list")
        self._rounds += 1
        self._calls += len(calls)
        if self._rounds > self.max_rounds or self._calls > self.max_calls:
            raise ToolExecutionError("tool call budget exhausted")
        prepared = []
        ids = set()
        # Validate the whole batch before invoking any part of it.
        for call in calls:
            try:
                call_id, fn = call["id"], call["function"]
                name, encoded = fn["name"], fn["arguments"]
                if (call["type"] != "function" or not isinstance(call_id, str) or not call_id or call_id in ids
                        or not isinstance(name, str) or not isinstance(encoded, str)):
                    raise ValueError
                args = json.loads(encoded)
                fingerprint = json.dumps([name, args], sort_keys=True, allow_nan=False, separators=(",", ":"))
            except (KeyError, TypeError, ValueError):
                raise ModelProtocolError("invalid tool call identity or arguments") from None
            ids.add(call_id)
            tool = self.allowed.get(name)
            if tool is None:
                raise ToolExecutionError("model requested a tool outside the request allowlist")
            try:
                valid = isinstance(args, dict) and tool.validator.is_valid(args)
            except Exception:
                raise ToolExecutionError("tool parameter schema could not be resolved") from None
            if not valid:
                raise ToolExecutionError("tool arguments do not match the registered schema")
            prior = self._results.get(call_id)
            if prior is not None and prior[0] != fingerprint:
                raise ToolExecutionError("model reused a tool call ID with different arguments")
            prepared.append((call_id, tool, args, fingerprint))

        results = []
        for call_id, tool, args, fingerprint in prepared:
            if call_id not in self._results:
                self.started = True
                try:
                    value = tool.callback(args)
                    result = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, allow_nan=False)
                except Exception:
                    raise ToolExecutionError(f"tool callback failed: {tool.name}") from None
                self._results[call_id] = fingerprint, result
            results.append({"role": "tool", "tool_call_id": call_id, "content": self._results[call_id][1]})
        body["messages"].append({"role": "assistant", "content": content, "tool_calls": calls})
        body["messages"].extend(results)

    def complete(self, endpoint, http, body):
        body = self._payload(body)
        while True:
            with endpoint.open(http, "chat/completions", body=body) as response:
                data = response.json()
            try:
                choice = data["choices"][0]
                message = choice["message"]
                calls = message.get("tool_calls")
                finish = choice.get("finish_reason")
            except (KeyError, IndexError, TypeError, AttributeError):
                raise ModelProtocolError("invalid chat completion") from None
            if finish != "tool_calls":
                if calls:
                    raise ModelProtocolError("incomplete tool call")
                return data
            self._run(body, calls, message.get("content"))

    def stream(self, endpoint, http, body):
        body = self._payload(body)
        while True:
            calls, text = {}, []
            reason = None
            with endpoint.open(http, "chat/completions", body=body, events=True) as events:
                for event in events:
                    if not event.data:
                        continue
                    if event.data == "[DONE]":
                        break
                    try:
                        data = json.loads(event.data)
                        if data["choices"] == [] and "usage" in data:
                            continue
                        choice = data["choices"][0]
                        delta = choice["delta"]
                        piece = delta.get("content")
                        fragments = delta.get("tool_calls") or []
                        if piece is not None and not isinstance(piece, str):
                            raise ValueError
                        if reason is not None and (piece or fragments):
                            raise ValueError
                        self._merge(calls, fragments)
                        reason = choice.get("finish_reason") or reason
                    except (KeyError, IndexError, TypeError, ValueError, AttributeError):
                        raise ModelProtocolError("invalid streamed tool or text delta") from None
                    if piece:
                        text.append(piece)
                        yield piece
                else:
                    raise ModelProtocolError("chat stream ended before [DONE]")
            if reason != "tool_calls":
                if calls:
                    raise ModelProtocolError("incomplete streamed tool call")
                return
            if set(calls) != set(range(len(calls))):
                raise ModelProtocolError("noncontiguous streamed tool call indices")
            self._run(body, [calls[i] for i in range(len(calls))], "".join(text) or None)

    def _merge(self, calls, fragments):
        for fragment in fragments:
            index = fragment["index"]
            if type(index) is not int or not 0 <= index < self.max_calls:
                raise ValueError
            target = calls.setdefault(index, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
            if fragment.get("type") not in (None, "function"):
                raise ValueError
            target["id"] += fragment.get("id") or ""
            fn = fragment.get("function") or {}
            target["function"]["name"] += fn.get("name") or ""
            target["function"]["arguments"] += fn.get("arguments") or ""
