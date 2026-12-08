import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest

from atlas_richie.ai import (ChatRequest, ChatService, ModelCircuitPolicy, ModelEndpoint, ModelProtocolError,
                             ToolCallback, ToolExecutionError, ToolRegistry)
from atlas_richie.http import HttpClient, HttpStatusError


SCHEMA = {"type": "object", "$defs": {"code": {"type": "string", "minLength": 1}},
          "properties": {"code": {"$ref": "#/$defs/code"}}, "required": ["code"], "additionalProperties": False}
REQUEST = ChatRequest([{"role": "user", "content": "Track my parcel"}], tool_names=("unknown", "track"))


def tool_call(name="track", value="A", call_id="one"):
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": json.dumps({"code": value})}}


def completion(*calls):
    return {"choices": [{"message": {"role": "assistant", "content": None if calls else "arrived",
                                     "tool_calls": list(calls)}, "finish_reason": "tool_calls" if calls else "stop"}]}


def frames(deltas, *, finish=None, done=True):
    data = [json.dumps({"choices": [{"index": 0, "delta": delta, "finish_reason": None}]}) for delta in deltas]
    if finish:
        data.append(json.dumps({"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]}))
    if done:
        data.append("[DONE]")
    return "".join("data: " + part + "\n\n" for part in data).encode()


@pytest.fixture
def service():
    calls = []
    replies = []
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append(body)
            status, reply = replies.pop(0) if replies else (400, {})
            wire = reply if isinstance(reply, bytes) else json.dumps(reply).encode()
            self.send_response(status)
            self.send_header("Content-Type", "text/event-stream" if isinstance(reply, bytes) else "application/json")
            self.send_header("Content-Length", str(len(wire)))
            self.end_headers()
            self.wfile.write(wire)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server, HttpClient() as http:
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": .02}, daemon=True)
        worker.start()
        models = {name: ModelEndpoint(f"http://127.0.0.1:{server.server_port}/v1", name) for name in ("a", "b")}
        def build(callback, **limits):
            tools = [ToolCallback("track", "Track a parcel", SCHEMA, callback),
                     ToolCallback("track", "Collision", SCHEMA, lambda _: pytest.fail()),
                     ToolCallback("other", "Private", SCHEMA, lambda _: pytest.fail())]
            return ChatService(http, models, default="a", fallbacks=["b"], tool_registry=ToolRegistry(tools, **limits),
                               circuit_policy=ModelCircuitPolicy(failure_threshold=1))
        try:
            yield build, calls, replies
        finally:
            server.shutdown()
            worker.join()


def test_allowlist_local_ref_fallback_and_same_call_id(service):
    build, calls, replies = service
    effects = []
    def callback(args):
        effects.append(args)
        return {"status": "done"}
    chat = build(callback)
    replies.extend([(503, {}), (200, completion(tool_call())), (200, completion(tool_call())), (200, completion())])
    response = chat.call(REQUEST)
    assert (response.model, response.content) == ("b", "arrived")
    assert effects == [{"code": "A"}]
    assert [body["model"] for body in calls] == ["a", "b", "b", "b"]
    assert all([tool["function"]["name"] for tool in body["tools"]] == ["track"] for body in calls)
    assert calls[1]["messages"] == list(REQUEST.messages)
    results = [m for m in calls[-1]["messages"] if m["role"] == "tool"]
    assert len(results) == 2 and results[0] == results[1]
    assert results[0]["tool_call_id"] == "one" and json.loads(results[0]["content"]) == {"status": "done"}


@pytest.mark.parametrize("bad", [
    tool_call("other", call_id="two"), tool_call(value=42, call_id="two"), tool_call(call_id="one"),
])
def test_whole_batch_is_validated_before_effects(service, bad):
    build, calls, replies = service
    chat = build(lambda _: pytest.fail())
    replies.append((200, completion(tool_call(), bad)))
    with pytest.raises((ToolExecutionError, ModelProtocolError)):
        chat.call(REQUEST)
    assert len(calls) == 1


def test_callback_failure_does_not_open_model_circuit_or_replay(service):
    build, calls, replies = service
    def broken(args):
        raise ConnectionError("sensitive tool data")
    chat = build(broken)
    replies.append((200, completion(tool_call())))
    with pytest.raises(ToolExecutionError) as error:
        chat.call(REQUEST)
    assert "sensitive" not in str(error.value)
    assert len(calls) == 1 and chat.is_model_available("a")


@pytest.mark.parametrize("stream", [False, True])
def test_http_failure_after_tool_disables_model_fallback(service, stream):
    build, calls, replies = service
    effects = []
    chat = build(effects.append)
    first = frames([{"tool_calls": [{"index": 0, **tool_call()}]}], finish="tool_calls") if stream else completion(tool_call())
    replies.extend([(200, first), (503, {})])
    with pytest.raises(HttpStatusError):
        list(chat.stream(REQUEST)) if stream else chat.call(REQUEST)
    assert effects == [{"code": "A"}] and [b["model"] for b in calls] == ["a", "a"]
    assert not chat.is_model_available("a")


def test_stream_fragments_execute_only_after_finished_frame(service):
    build, calls, replies = service
    effects = []
    chat = build(effects.append)
    fragments = [
        {"tool_calls": [{"index": 0, "id": "one", "type": "function", "function": {"name": "tr", "arguments": ""}}]},
        {"tool_calls": [{"index": 0, "function": {"name": "ack", "arguments": '{"code":'}}]},
        {"tool_calls": [{"index": 0, "function": {"arguments": '"A"}'}}]},
    ]
    replies.extend([(200, frames(fragments, finish="tool_calls")), (200, frames([{"content": "delivered"}], finish="stop"))])
    assert list(chat.stream(REQUEST)) == ["delivered"]
    assert effects == [{"code": "A"}]
    assert calls[1]["messages"][-1] == {"role": "tool", "tool_call_id": "one", "content": "null"}


@pytest.mark.parametrize("finish,done", [("length", True), ("tool_calls", False), (None, True)])
def test_cut_off_tool_stream_never_executes(service, finish, done):
    build, calls, replies = service
    chat = build(lambda _: pytest.fail())
    replies.append((200, frames([{"tool_calls": [{"index": 0, **tool_call()}]}], finish=finish, done=done)))
    with pytest.raises(ModelProtocolError):
        list(chat.stream(REQUEST))
    assert len(calls) == 1


@pytest.mark.parametrize("uri", ["https://example.invalid/schema", "file:///private/schema"])
def test_registry_allows_only_local_refs(uri):
    with pytest.raises(ValueError, match="fragment"):
        ToolRegistry([ToolCallback("track", "", {"type": "object", "properties": {"x": {"$ref": uri}}}, lambda _: 1)])


def test_reused_id_with_different_args_and_callback_budget(service):
    build, calls, replies = service
    effects = []
    chat = build(effects.append)
    replies.extend([(200, completion(tool_call())), (200, completion(tool_call(value="B")))])
    with pytest.raises(ToolExecutionError, match="reused"):
        chat.call(REQUEST)
    assert effects == [{"code": "A"}]
    chat = build(effects.append, max_calls=1)
    replies.append((200, completion(tool_call(call_id="two"), tool_call(call_id="three"))))
    with pytest.raises(ToolExecutionError, match="budget"):
        chat.call(REQUEST)
    assert effects == [{"code": "A"}]


def test_no_authorized_tools_never_execute(service):
    build, calls, replies = service
    chat = build(lambda _: pytest.fail())
    replies.append((200, completion(tool_call())))
    with pytest.raises(ToolExecutionError):
        chat.call(ChatRequest(REQUEST.messages))
    assert "tools" not in calls[0]


def test_closing_stream_with_partial_arguments_has_no_effect(service):
    build, calls, replies = service
    chat = build(lambda _: pytest.fail())
    replies.append((200, frames([
        {"tool_calls": [{"index": 0, "type": "function", "id": "one", "function": {"name": "track"}}]},
        {"content": "Checking"}, {"tool_calls": [{"index": 0, "function": {"arguments": '{"code":"A"}'}}]},
    ], finish="tool_calls")))
    stream = chat.stream(REQUEST)
    assert next(stream) == "Checking"
    stream.close()
    assert len(calls) == 1 and chat.is_model_available("a")


def test_registry_resolves_first_registration_and_copies_definitions():
    first = ToolCallback("a", "first", SCHEMA, lambda _: 1)
    registry = ToolRegistry([first, ToolCallback("a", "second", SCHEMA, lambda _: 2)])
    assert registry.registered_names == ("a",)
    tool, = registry.resolve(("missing", "a"))
    assert tool.description == "first" and tool.callback({}) == 1
    tool.parameters.clear()
    assert registry.resolve(("a",))[0].parameters == SCHEMA
