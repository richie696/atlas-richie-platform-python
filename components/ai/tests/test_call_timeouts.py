import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.parse import parse_qs, urlsplit

import pytest
from websockets.sync.server import serve

from atlas_richie.ai import (ApiKeyPool, ChatRequest, ChatService, DashScopeTokenIssuer, IssuedHeaders, ModelEndpoint,
                            MultimodalService, StsScope, VoiceStsService)
from atlas_richie.ai import realtime
from atlas_richie.ai.realtime import open_voice_session
from atlas_richie.http import HttpClient, HttpTimeout

BUDGET = HttpTimeout(connect=1, read=2, write=3, pool=4)


class Capture:
    def __init__(self):
        self.requests = []

    def intercept(self, request, proceed):
        self.requests.append(request)
        return proceed(request)


def test_endpoint_timeout_covers_sync_stream_pooled_and_multipart():
    capture = Capture()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            if self.path.endswith("transcriptions"):
                data = b'{"text":"transcribed"}'
                media = "application/json"
            elif json.loads(body)["stream"]:
                data = b'data: {"choices":[{"delta":{"content":"ok"}}]}\n\ndata: [DONE]\n\n'
                media = "text/event-stream"
            else:
                data = json.dumps({"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]}).encode()
                media = "application/json"
            self.send_response(200)
            self.send_header("Content-Type", media)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server, HttpClient(interceptors=[capture]) as http:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            base = f"http://127.0.0.1:{server.server_port}/v1"
            chat = ChatService(http, {"live": ModelEndpoint(base, "m", api_key="k", timeout=BUDGET)}, default="live")
            assert chat.call(ChatRequest([{"role": "user", "content": "hi"}])).content == "ok"
            assert "".join(chat.stream(ChatRequest([{"role": "user", "content": "hi"}]))) == "ok"
            pooled = ModelEndpoint(base, "m", key_pool=ApiKeyPool(["pooled-key"]), timeout=BUDGET)
            media = MultimodalService(http, transcription={"live": pooled})
            assert media.transcribe("live", b"audio", filename="a.wav", media_type="audio/wav") == "transcribed"
            assert ModelEndpoint(base, "m", api_key="k").request("chat/completions", {}).timeout is None
            with pytest.raises(ValueError):
                ModelEndpoint(base, "m", api_key="k", timeout=2)
        finally:
            server.shutdown()
            thread.join()
    assert len(capture.requests) == 3
    assert all(request.timeout == BUDGET for request in capture.requests)


def test_token_issuer_timeout_is_configurable_and_validated():
    now, master = [100.0], "st-local-master"
    scope = StsScope("voice-app", "dashscope", "voice-chat", "qwen", "wss://local.invalid/voice")
    with pytest.raises(ValueError):
        DashScopeTokenIssuer(scope, "https://dashscope.aliyuncs.com/api/v1/tokens", lambda: master, timeout=5)

    class Provider(BaseHTTPRequestHandler):
        def do_POST(self):
            parsed = urlsplit(self.path)
            assert parsed.path == "/api/v1/tokens" and self.headers["Authorization"] == "Bearer " + master
            lifetime = int(parse_qs(parsed.query)["expire_in_seconds"][0])
            body = json.dumps({"token": "st-provider-temporary", "expires_at": now[0] + lifetime}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Provider) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            issuer = DashScopeTokenIssuer(scope, f"http://127.0.0.1:{server.server_port}/api/v1/tokens",
                                          lambda: master, timeout=BUDGET)
            ticket = VoiceStsService({scope: issuer}, clock=lambda: now[0]).issue(scope, ttl=3)
            assert ticket.headers_for(scope) == {"Authorization": "Bearer st-provider-temporary"}
            assert ticket.provider_expires_at == 103.0
        finally:
            server.shutdown()
            thread.join()


def test_voice_session_timeouts_are_configurable_and_validated(monkeypatch):
    scope = StsScope("voice-app", "dashscope", "voice-chat", "local-model", "ws://127.0.0.1:1/realtime")
    issuer = lambda *args: IssuedHeaders({"Authorization": "Bearer st-local-test"}, 130)
    ticket = VoiceStsService({scope: issuer}, clock=lambda: 100.0).issue(scope)
    for invalid in (0, -1, float("inf"), float("nan"), True, "10"):
        with pytest.raises(ValueError):
            with open_voice_session(ticket, scope, open_timeout=invalid):
                pass
        with pytest.raises(ValueError):
            with open_voice_session(ticket, scope, close_timeout=invalid):
                pass

    recorded = []
    real_connect = realtime.connect

    def spy(url, **kwargs):
        recorded.append(kwargs)
        return real_connect(url, **kwargs)

    monkeypatch.setattr(realtime, "connect", spy)

    def handler(socket):
        # Read the session.update the component sends first, so the server never closes under it.
        socket.recv(timeout=2)
        socket.send(json.dumps({"type": "response.done"}))

    with serve(handler, "127.0.0.1", 0) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            url = f"ws://127.0.0.1:{server.socket.getsockname()[1]}/realtime"
            live = StsScope("voice-app", "dashscope", "voice-chat", "local-model", url)
            live_ticket = VoiceStsService({live: issuer}, clock=lambda: 100.0).issue(live)
            with open_voice_session(live_ticket, live, open_timeout=5, close_timeout=5) as voice:
                configured = [event.kind for event in voice.events()]
            with open_voice_session(live_ticket, live) as voice:
                defaults = [event.kind for event in voice.events()]
        finally:
            server.shutdown()
            thread.join()
    assert configured == defaults == ["audio_sentence_end", "session_end"]
    assert [(kwargs["open_timeout"], kwargs["close_timeout"]) for kwargs in recorded] == [(5, 5), (10, 3)]
