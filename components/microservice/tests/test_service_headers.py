import asyncio
from atlas_richie.http import HttpRequest
from atlas_richie.microservice import AsyncServiceHeaders, HeaderMiddleware, ServiceHeaders, current_headers


def test_concurrent_inbound_and_outbound_metadata():
    async def run():
        downstream = ServiceHeaders(["https://internal"])
        recorded = {}
        async def app(scope, receive, send):
            await asyncio.sleep(0)
            req = downstream.intercept(HttpRequest.get("https://internal/orders"), lambda req: req)
            other = downstream.prepare(HttpRequest.get("https://outside/orders"))
            assert not other.headers and "authorization" not in req.headers
            assert req.headers["x-request-id"] == scope["id"]
            async def next_step(r):
                return r
            explicit = await AsyncServiceHeaders(["https://internal"]).intercept(
                HttpRequest.get("https://internal/orders", headers={"x-request-id":"explicit"}), next_step)
            assert explicit.headers["x-request-id"] == "explicit"
            await send({"type": "http.response.start", "status": 200})
        middleware = HeaderMiddleware(app, response_headers=("x-request-id",))
        async def invoke(key):
            async def send(message):
                recorded[key] = message["headers"]
            await middleware({"type":"http","id":key,"headers":[(b"x-request-id",key.encode()),(b"authorization",b"private")]},
                             None,send)
        await asyncio.gather(invoke("a"), invoke("b"))
        assert dict(recorded["a"])[b"x-request-id"] == b"a" and not current_headers()
    asyncio.run(run())


def test_real_sync_async_clients_correlate_only_trusted_destinations():
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    from atlas_richie.http import AsyncHttpClient, HttpClient
    from atlas_richie.microservice import request_headers

    records = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            records.append((self.headers["X-Request-Id"], self.headers.get("X-Canary-Id")))
            self.send_response(204)
            self.end_headers()

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        origin = f"http://127.0.0.1:{server.server_port}"
        sync_policy = ServiceHeaders([origin])
        try:
            with request_headers([("x-request-id", "inbound"), ("x-canary-id", "test")]):
                with HttpClient(interceptors=[sync_policy], request_id_factory=sync_policy.request_id) as client:
                    client.send(HttpRequest.get(origin)).require_success()
                    client.send(HttpRequest.get(origin, headers={"X-Request-Id": "explicit"})).require_success()
                async def untrusted():
                    policy = AsyncServiceHeaders([])
                    async with AsyncHttpClient(interceptors=[policy], request_id_factory=policy.request_id) as client:
                        (await client.send(HttpRequest.get(origin))).require_success()
                asyncio.run(untrusted())
        finally:
            server.shutdown()
            thread.join()

    assert records[:2] == [("inbound", "test"), ("explicit", "test")]
    assert records[2][0] and records[2][0] != "inbound" and records[2][1] is None
