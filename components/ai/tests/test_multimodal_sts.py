import base64
import json
from dataclasses import replace
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest

from atlas_richie.ai import ApiKeyPool, IssuedHeaders, ModelEndpoint, MultimodalService, StsScope, VoiceStsService
from atlas_richie.http import HttpClient


def test_scoped_media_models_use_json_binary_and_multipart_over_http():
    calls = []
    image = b"test-image"
    audio = b"test-audio"

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            if self.path.endswith("transcriptions"):
                parts = BytesParser(policy=policy.default).parsebytes(
                    ("Content-Type: " + self.headers["Content-Type"] + "\r\n\r\n").encode() + body)
                fields = {p.get_param("name", header="content-disposition"): p for p in parts.iter_parts()}
                assert fields["file"].get_filename() == "sample.wav"
                assert fields["file"].get_content_type() == "audio/wav"
                assert fields["file"].get_payload(decode=True) == audio
                payload = {"model": fields["model"].get_payload(decode=True).decode()}
                output = b'{"text":"local transcription"}'
            elif self.path.endswith("/audio/speech"):
                payload = json.loads(body)
                assert (payload["input"], payload["voice"], payload["response_format"]) == ("read", "local", "wav")
                output = audio
            else:
                payload = json.loads(body)
                assert (payload["prompt"], payload["size"]) == ("draw", "256x256")
                output = json.dumps({"data": [{"b64_json": base64.b64encode(image).decode()}]}).encode()
            calls.append((self.path, payload["model"], self.headers["Authorization"]))
            self.send_response(200)
            self.send_header("Content-Type", "audio/wav" if self.path.endswith("/audio/speech") else "application/json")
            self.send_header("Content-Length", str(len(output)))
            self.end_headers()
            self.wfile.write(output)

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server, HttpClient() as http:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            def endpoint(model):
                return ModelEndpoint(f"http://127.0.0.1:{server.server_port}/v1", model,
                                     key_pool=ApiKeyPool([f"test-{model}"]))
            media = MultimodalService(http, images={"app": endpoint("image")}, speech={"app": endpoint("tts")},
                                      transcription={"app": endpoint("stt")})
            assert media.generate_image("app", "draw", size="256x256")[0].content == image
            assert media.synthesize("app", "read", voice="local", output_format="wav") == audio
            assert media.transcribe("app", audio, filename="sample.wav", media_type="audio/wav") == "local transcription"
            with pytest.raises(KeyError):
                media.generate_image("other", "draw")
        finally:
            server.shutdown()
            thread.join()
    assert calls == [("/v1/images/generations", "image", "Bearer test-image"),
                     ("/v1/audio/speech", "tts", "Bearer test-tts"),
                     ("/v1/audio/transcriptions", "stt", "Bearer test-stt")]


def test_ticket_expiry_scope_and_secret_safe_signer_errors():
    scope = StsScope("business-a", "local", "voice", "m1", "ws://127.0.0.1/voice", tenant_id=7)
    other = replace(scope, business="business-b", auth_domain="x-api-key")
    calls, now = [], [100.]
    provider_headers = {"Authorization": "Bearer ephemeral-test-a"}

    def issue_a(requested, since, lifetime):
        calls.append((requested, since, lifetime))
        return IssuedHeaders(provider_headers, since + 200)

    def issue_b(requested, since, lifetime):
        return IssuedHeaders({"x-api-key": "ephemeral-test-b"}, since + 2)

    def broken(*_):
        raise ValueError("ephemeral-test-b")

    invalid = replace(scope, auth_domain="bad")
    service = VoiceStsService({scope: issue_a, other: issue_b, invalid: broken},
                              default_ttl=5, clock=lambda: now[0])
    ticket = service.issue(scope)
    second = service.issue(other, ttl=90)
    provider_headers.clear()
    assert ticket.headers_for(scope) == {"Authorization": "Bearer ephemeral-test-a"}
    ticket.headers_for(scope).clear()
    assert second.headers_for(other) == {"x-api-key": "ephemeral-test-b"}
    for different in (other, replace(scope, tenant_id=8), replace(scope, capability="speech"), replace(scope, model="m2"),
                      replace(scope, endpoint="ws://127.0.0.1/unregistered"), replace(scope, auth_domain="key")):
        with pytest.raises(PermissionError):
            ticket.headers_for(different)
    with pytest.raises(LookupError):
        service.issue(replace(scope, model="unknown"))
    with pytest.raises(RuntimeError) as exc:
        service.issue(invalid)
    assert "ephemeral" not in repr(ticket) + repr(second) + str(exc.value)
    assert calls == [(scope, 100., 5)]
    now[0] += 2
    with pytest.raises(PermissionError):
        second.headers_for(other)
    now[0] += 3
    with pytest.raises(PermissionError):
        ticket.headers_for(scope)
