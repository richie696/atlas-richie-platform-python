import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest
from atlas_richie.ai import ChatRequest, ChatService, EmbeddingModel, ModelEndpoint, ModelProtocolError
from atlas_richie.http import HttpClient, HttpStatusError


@pytest.fixture
def provider():
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            model = body["model"]
            requests.append((self.path, self.headers.get("Authorization"), body))
            status = {"busy": 429, "invalid": 400}.get(model, 200)
            if model == "recover" and sum(r[2]["model"] == model for r in requests) <= 2:
                status = 503
            if self.headers.get("Authorization") == "Bearer test-rate-limited":
                status = 429
            media = "application/json"
            if status != 200:
                data = b"{}"
            elif self.path == "/v1/embeddings":
                rows = [{"index": idx, "embedding": [len(text), 0.5]} for idx, text in enumerate(body["input"])]
                data = json.dumps({"data": rows[::-1]}).encode()
            elif body["stream"]:
                media = "text/event-stream"
                data = b'data: {"choices":[{"delta":{"content":"first"}}]}\n\n'
                if model != "cut":
                    data += b"data: [DONE]\n\n"
            else:
                data = json.dumps({"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
                                   "usage": {"total_tokens": 3}}).encode()
            self.send_response(status)
            self.send_header("Content-Type", media)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server, HttpClient() as http:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            models = {name: ModelEndpoint(f"http://127.0.0.1:{server.server_port}/v1", name, "test-key")
                      for name in ("good", "busy", "invalid", "cut", "recover")}
            chat = ChatService(http, models, default="good", scenes={"reports": ["missing", "busy", "busy"]},
                               fallbacks=["good"])
            yield chat, requests
        finally:
            server.shutdown()
            thread.join()


def test_chat_routing_usage_and_non_retryable_errors(provider):
    chat, calls = provider
    request = ChatRequest([{"role": "user", "content": "hello"}], scene="reports", temperature=0.0)
    assert chat.routes(request) == ("busy", "good")
    response = chat.call(request)
    assert (response.content, response.model, response.finish_reason, response.usage) == ("ok", "good", "stop", {"total_tokens": 3})
    assert [body["model"] for _, _, body in calls] == ["busy", "good"]
    assert calls[-1][:2] == ("/v1/chat/completions", "Bearer test-key")
    assert calls[-1][2]["temperature"] == 0.0
    with pytest.raises(HttpStatusError) as error:
        chat.call(ChatRequest(request.messages, model="invalid"))
    assert error.value.status_code == 400
    assert calls[-1][2]["model"] == "invalid"


def test_stream_fallback_and_incomplete_response_after_first_token(provider):
    chat, calls = provider
    messages = [{"role": "user", "content": "hello"}]
    assert list(chat.stream(ChatRequest(messages, model="busy"))) == ["first"]
    chunks = chat.stream(ChatRequest(messages, model="cut"))
    assert next(chunks) == "first"
    with pytest.raises(ModelProtocolError):
        next(chunks)
    assert [body["model"] for _, _, body in calls] == ["busy", "good", "cut"]


def test_embedding_order_and_dimensions(provider):
    chat, _ = provider
    embeddings = EmbeddingModel(chat.http, chat.models["good"], dimensions=2)
    assert embeddings.embed_batch(["x", "long"]) == [[1, 0.5], [4, 0.5]]
    assert embeddings.embed("x") == (1, 0.5)
    assert embeddings.dimensions() == 2
    with pytest.raises(ModelProtocolError):
        EmbeddingModel(chat.http, chat.models["good"], dimensions=3).embed("x")


def test_unavailable_models_fail_before_network_io(provider):
    chat, calls = provider
    isolated = ChatService(chat.http, chat.models, default="good")
    with pytest.raises(ValueError, match="no registered"):
        isolated.call(ChatRequest([{"role": "user", "content": "hello"}], model="missing"))
    assert not calls


def test_pool_rotates_after_rate_limit_without_leaking_secrets(provider, caplog):
    from atlas_richie.ai import ApiKeyPool

    chat, calls = provider
    pool = ApiKeyPool(["test-rate-limited", "test-working"], wait_timeout=0.03, cooldown=60)
    endpoint = ModelEndpoint(chat.models["good"].base_url, "good", key_pool=pool)
    pooled = ChatService(chat.http, {"local": endpoint}, default="local")
    request = ChatRequest([{"role": "user", "content": "hello"}])
    assert pooled.call(request).content == "ok"
    assert list(pooled.stream(request)) == ["first"]
    assert [headers for _, headers, _ in calls] == [
        "Bearer test-rate-limited", "Bearer test-working", "Bearer test-working"]
    for raw in ("test-rate-limited", "test-working"):
        assert raw not in repr(endpoint) + repr(pool) + caplog.text


def test_stream_holds_exclusive_lease_until_consumed_closed_or_failed(provider):
    from atlas_richie.ai import ApiKeyPool, CredentialUnavailable

    chat, _ = provider
    pool = ApiKeyPool(["test-key"], wait_timeout=0.01)
    good = ModelEndpoint(chat.models["good"].base_url, "good", key_pool=pool)
    cut = ModelEndpoint(chat.models["cut"].base_url, "cut", key_pool=pool)
    pooled = ChatService(chat.http, {"good": good, "cut": cut}, default="good")
    request = ChatRequest([{"role": "user", "content": "hello"}])
    stream = pooled.stream(request)
    assert next(stream) == "first"
    with pytest.raises(CredentialUnavailable):
        pooled.call(request)
    stream.close()
    assert list(pooled.stream(request)) == ["first"]
    with pytest.raises(ModelProtocolError):
        list(pooled.stream(ChatRequest(request.messages, model="cut")))
    assert pooled.call(request).content == "ok"


def test_pool_waiters_wake_on_release_and_own_distinct_credentials():
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier, Event

    from atlas_richie.ai import ApiKeyPool

    pool = ApiKeyPool(["test-a", "test-b"], wait_timeout=2)
    acquired, release = Barrier(3), Event()

    def hold():
        with pool.borrow() as key:
            acquired.wait(2)
            assert release.wait(2)
            return key

    def wait_for_one():
        with pool.borrow() as key:
            return key

    with ThreadPoolExecutor(3) as workers:
        first, second = workers.submit(hold), workers.submit(hold)
        acquired.wait(2)
        waiting = workers.submit(wait_for_one)
        with pytest.raises(TimeoutError):
            waiting.result(timeout=.03)
        release.set()
        assert {first.result(), second.result()} == {"test-a", "test-b"}
        assert waiting.result() in {"test-a", "test-b"}


def test_authenticated_tenant_account_scopes_isolate_routing_leases_and_cooldowns(provider):
    from atlas_richie.ai import CredentialScope, CredentialUnavailable, ScopedKeyPools

    chat, calls = provider
    a = CredentialScope("account-1", 7)
    b = CredentialScope("account-1", 8)
    c = CredentialScope("account-2", 7)
    with pytest.raises(ValueError, match="multiple scopes"):
        ScopedKeyPools({a: ["same-secret"], b: ["same-secret"]})
    pools = ScopedKeyPools({a: ["test-rate-limited"], b: ["tenant-eight"], c: ["other-account"]},
                           wait_timeout=0.01, cooldown=60)
    endpoints = {scope: ModelEndpoint(chat.models["good"].base_url, "good", key_pool=pools.for_scope(scope))
                 for scope in (a, b, c)}
    with pytest.raises(ValueError, match="scope"):
        ChatService(chat.http, {"a": endpoints[a], "foreign": endpoints[b]}, default="a", credential_scope=a)
    with pytest.raises(ValueError, match="scope"):
        ChatService(chat.http, {"a": endpoints[a]}, default="a", credential_scope=c)
    request = ChatRequest([{"role": "user", "content": "test"}])
    def call(scope):
        return ChatService(chat.http, {"m": endpoints[scope]}, default="m", credential_scope=scope).call(request)
    with pytest.raises(HttpStatusError) as error:
        call(a)
    assert error.value.status_code == 429
    with pytest.raises(CredentialUnavailable):
        call(a)
    assert call(b).content == call(c).content == "ok"
    assert [hdr for _, hdr, _ in calls] == ["Bearer test-rate-limited", "Bearer tenant-eight", "Bearer other-account"]


def test_model_circuit_skips_failed_model_then_recovers_across_call_and_stream(provider):
    from atlas_richie.ai import ModelCircuitPolicy

    base, requests = provider
    clock = [10.]
    chat = ChatService(base.http, base.models, default="recover", fallbacks=["good"],
                       circuit_policy=ModelCircuitPolicy(2, 5, lambda: clock[0]))
    req = ChatRequest([{"role": "user", "content": "hello"}])
    assert chat.call(req).model == "good"
    assert list(chat.stream(req)) == ["first"]
    assert not chat.is_model_available("recover") and chat.is_model_available("good")
    assert chat.call(req).model == "good"
    assert [body["model"] for _, _, body in requests] == ["recover", "good", "recover", "good", "good"]
    clock[0] = 15.
    assert chat.is_model_available("recover")
    assert list(chat.stream(req)) == ["first"]
    assert chat.call(req).model == "recover"
    assert [body["model"] for _, _, body in requests][-2:] == ["recover", "recover"]


def test_circuit_observes_failed_stream_once_and_keeps_cancellation_neutral(provider):
    from atlas_richie.ai import ModelCircuitOpen, ModelCircuitPolicy

    base, requests = provider
    req = ChatRequest([{"role": "user", "content": "hello"}])
    chat = ChatService(base.http, base.models, default="cut", circuit_policy=ModelCircuitPolicy(1, 60))
    abandoned = chat.stream(req)
    assert next(abandoned) == "first"
    abandoned.close()
    assert chat.is_model_available("cut")
    with pytest.raises(ModelProtocolError):
        list(chat.stream(req))
    assert not chat.is_model_available("cut")
    with pytest.raises(ModelCircuitOpen):
        chat.call(req)
    assert [body["model"] for _, _, body in requests] == ["cut", "cut"]
    assert chat.call(ChatRequest(req.messages, fallbacks=["good"])).model == "good"
    with pytest.raises(HttpStatusError):
        chat.call(ChatRequest(req.messages, model="invalid"))
    assert chat.is_model_available("invalid")


def test_circuit_late_completion_single_probe_and_cancellation():
    from atlas_richie.ai import ModelCircuitBreaker, ModelCircuitOpen, ModelCircuitPolicy

    clock = [1.]
    breaker = ModelCircuitBreaker(ModelCircuitPolicy(1, 5, lambda: clock[0]))
    with breaker.attempt("local"):
        with pytest.raises(ModelProtocolError):
            with breaker.attempt("local"):
                raise ModelProtocolError("invalid response")
    assert not breaker.available("local")
    clock[0] = 6.
    with pytest.raises(GeneratorExit):
        with breaker.attempt("local"):
            assert not breaker.available("local")
            with pytest.raises(ModelCircuitOpen):
                with breaker.attempt("local"):
                    pytest.fail("a second recovery probe was admitted")
            raise GeneratorExit
    assert breaker.available("local")
    with breaker.attempt("local"):
        pass
    assert breaker.available("local")
