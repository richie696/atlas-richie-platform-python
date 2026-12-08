# atlas-richie-microservice

Install `HeaderMiddleware` in the ASGI application. Use `ServiceHeaders` or
`AsyncServiceHeaders` as an interceptor for atlas-richie-http, with explicit
destination origins. Supply absolute outbound request URLs and leave transport
redirect following disabled. The default policy forwards correlation and
presentation metadata. Applications can explicitly allow additional authenticated
metadata after inbound authentication. Caller-specified headers take precedence.
Use the HTTP component's audit sink to observe method, route and outcome.

Set `response_headers` to supported metadata names to echo them on responses.
Task-local context is restored after success, errors and cancellation.

Pass the same trusted-origin policy to the HTTP client's request ID factory so
its built-in audit events and the downstream receive the same inbound ID.

```python
from atlas_richie.http import HttpClient
from atlas_richie.microservice import ServiceHeaders

headers = ServiceHeaders(["https://orders.internal"])
client = HttpClient(interceptors=[headers], request_id_factory=headers.request_id)
```

For an async client, use `AsyncServiceHeaders` and `AsyncHttpClient` with the
same arguments. The HTTP client generates a fresh ID for unrelated origins.
