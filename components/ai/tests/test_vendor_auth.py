import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.parse import parse_qs, urlsplit

import pytest

from atlas_richie.ai import DashScopeTokenIssuer, StsScope, TencentTc3Signer, VoiceStsService
from atlas_richie.http import HttpClient, HttpRequest


def test_dashscope_exchange_and_provider_enforced_expiry_with_copied_header():
    now, echo_master = [100.], [False]
    master = "st-local-master"
    expiry = {}
    scope = StsScope("voice-app", "dashscope", "voice-chat", "qwen", "wss://local.invalid/voice")

    class Provider(BaseHTTPRequestHandler):
        def do_POST(self):
            parsed = urlsplit(self.path)
            assert parsed.path == "/api/v1/tokens" and self.headers["Authorization"] == "Bearer " + master
            lifetime = int(parse_qs(parsed.query)["expire_in_seconds"][0])
            token = master if echo_master[0] else "st-provider-temporary"
            expiry[token] = now[0] + lifetime
            body = json.dumps({"token": token, "expires_at": expiry[token]}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            secret = self.headers["Authorization"].removeprefix("Bearer ")
            self.send_response(200 if expiry.get(secret, 0) > now[0] else 401)
            self.end_headers()

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Provider) as server, HttpClient() as http:
        thread = Thread(target=server.serve_forever)
        thread.start()
        base = f"http://127.0.0.1:{server.server_port}"
        try:
            issuer = DashScopeTokenIssuer(scope, base + "/api/v1/tokens", lambda: master)
            service = VoiceStsService({scope: issuer}, clock=lambda: now[0])
            ticket = service.issue(scope, ttl=3)
            headers = ticket.headers_for(scope)
            assert headers == {"Authorization": "Bearer st-provider-temporary"}
            assert ticket.provider_expires_at == ticket.expires_at == 103.
            request = HttpRequest.get(base + "/resource", headers=headers)
            assert http.send(request).status_code == 200
            now[0] += 3
            assert http.send(request).status_code == 401
            echo_master[0] = True
            with pytest.raises(RuntimeError, match="issuance failed") as exc:
                service.issue(scope)
            assert master not in str(exc.value)
        finally:
            server.shutdown()
            thread.join()


def test_tencent_signature_matches_compiled_java_and_binds_bytes():
    signer = TencentTc3Signer(service="tts", action="TextToVoice", version="2019-08-23", region="ap-guangzhou",
                             secret_id="AKIDEXAMPLE", secret_key=lambda: "local-test-secret", clock=lambda: 1700000000)
    signed = signer.signed_request(b'{"Text":"hello"}')
    java_expected = ("TC3-HMAC-SHA256 Credential=AKIDEXAMPLE/2023-11-14/tts/tc3_request, "
                     "SignedHeaders=content-type;host;x-tc-action, "
                     "Signature=f067b251e5bbfd5b99505587bb34a36dc00a4bb587a576326f7c7aaa760fb1a8")
    assert signed.headers["Authorization"] == java_expected
    assert signed.headers["X-TC-Timestamp"] == "1700000000"
    assert "local-test-secret" not in repr(signed)
    assert signer.signed_request(b"{}").headers["Authorization"] != java_expected
