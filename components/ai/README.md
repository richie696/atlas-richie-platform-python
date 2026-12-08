# atlas-richie-ai

`ChatService` routes text requests to named OpenAI-compatible endpoints. Supply
a platform HTTP client and configure the base URL including its API version.

```python
from atlas_richie.ai import ChatRequest, ChatService, ModelEndpoint
from atlas_richie.http import HttpClient

with HttpClient() as http:
    endpoint = ModelEndpoint("http://localhost:8000/v1", "local-model")
    chat = ChatService(http, {"local": endpoint}, default="local")
    result = chat.call(ChatRequest([{"role": "user", "content": "Hello"}]))
    print(result.content, result.usage)
```

An explicit model takes priority over scene routes, followed by the default if
neither supplies a route. Request and service fallbacks follow in registration
order within their configured lists. Unregistered names and duplicates are
removed. Network failures, rate limiting and HTTP 5xx advance to the next
configured model. `stream(request)` yields text from SSE, closes the stream on
completion, and allows fallback only before the first text is delivered. Close
a partially consumed iterator explicitly (e.g. with `contextlib.closing`).

`EmbeddingModel(http, endpoint, dimensions=384).embed_batch(texts)` returns one vector per input,
ordered by the response index. Its single-text `embed` and `dimensions` methods implement the vector-core embedding contract. Chat/embedding protocol tests use a controlled
loopback HTTP server. Provider-specific operations verified locally are described below.

Local model acceptance used llama.cpp b12921 with stories260K. The chat client
completed a text request and consumed eight streamed chunks; the embedding
endpoint returned two vectors with 64 dimensions each.

## Model circuit breaker

Pass `circuit_policy=ModelCircuitPolicy(failure_threshold=3, open_seconds=60)`
to `ChatService` to enable the in-process breaker. Model aliases have independent
state within each service. Synchronous and streaming calls contribute to the
same consecutive failure count. Transport errors, HTTP 429 and 5xx, and invalid
provider responses count once after the endpoint has finished its credential
attempts. A complete success resets the count. Client input errors, credential
lease timeouts and early closure of a stream leave the count unchanged.

An open circuit skips its model before network I/O. Normal route fallback and
the stream's first-text replay boundary still apply. After the open interval,
one probe can run. A successful probe restores the model, a failed probe opens
it for another interval, and a cancelled probe allows another caller to try.
Use `chat.is_model_available(name)` to check admission without starting a probe.

## Request-scoped tool callbacks

Register host-owned callbacks and derive `tool_names` from the caller's
permissions before constructing the request. An empty selection exposes zero
tools. Unknown names are skipped; the first registration of each name wins.

```python
from atlas_richie.ai import ChatRequest, ChatService, ToolCallback, ToolRegistry

statuses = {"A123": "delivered"}
registry = ToolRegistry([ToolCallback(
    "parcel_status", "Look up a parcel by its tracking code",
    {"type": "object", "properties": {"code": {"type": "string"}},
     "required": ["code"], "additionalProperties": False},
    lambda args: {"status": statuses.get(args["code"], "unknown")},
)])
chat = ChatService(http, models, default="local", tool_registry=registry)
request = ChatRequest([{"role": "user", "content": "Where is parcel A123?"}],
                      tool_names=("parcel_status",))
result = chat.call(request)
```

Both `call` and `stream` execute authorized function calls and send each
result back with its original call ID. Draft 2020-12 parameter schemas
support local fragment references. Each batch is validated before its first
callback runs. A repeated call ID and identical arguments reuse the prior
result within this request. A changed argument for that ID, a denied tool or
a failing callback terminates the request. The registry defaults to a maximum
of eight tool rounds and 32 calls per request.

Model fallback stops when a callback starts or a stream exposes text. Streaming
tool arguments are assembled by call index. Execution requires both a
`tool_calls` finish reason and the SSE `[DONE]` marker. A truncated stream
leaves its pending callbacks unexecuted. Business operations that can be
retried across separate requests should implement idempotency in their own
datastore. Callback results are sent to the chosen model endpoint.

## Pooled credentials

Configure `ModelEndpoint(base_url, model, key_pool=ApiKeyPool(keys, wait_timeout=1, cooldown=30))`.
Each request leases one credential exclusively. When every credential is busy or
cooling down, the caller waits up to the configured deadline. HTTP 429 places
the current key in cooldown and tries another slot, with at most one attempt
per configured key count. Other status codes follow the normal model routing
policy. A stream owns its lease through completion, failure or explicit
iterator closure. The component emits no key values in logs or timeout errors.
For a shared host, create a `ScopedKeyPools` registry indexed by
`CredentialScope(account, tenant_id)`. Duplicate keys across scopes are rejected.
Obtain a pool with `for_scope(authenticated_scope)`, bind each model endpoint
to it, and pass the same `credential_scope` to the chat, embedding or multimodal
service. Construction rejects a mismatched endpoint before making requests.
Derive tenant and account from authenticated application state. An unscoped
pool remains available for single-identity processes.

## Compatible media endpoints

`MultimodalService(http, images=..., speech=..., transcription=...)` accepts a
separate business-name-to-endpoint mapping per capability. `generate_image`
decodes returned Base64 bytes or returns a provider URL without downloading it.
`synthesize` accepts a voice and response format and returns binary audio.
`transcribe` sends the model and audio as multipart form data and returns the
transcription. These calls use the endpoint's static or leased credential.
Local HTTP tests check the JSON, binary and multipart exchanges. Provider image
or speech inference requires a configured service supporting that capability.
`components/ai/tests/test_vendor_live.py` drives one real endpoint per
capability; see [Vendor cloud acceptance](#vendor-cloud-acceptance).

## Short-lived voice credentials

`VoiceStsService` dispatches only to signers registered for an exact
`StsScope(business, vendor, capability, model, endpoint, auth_domain, tenant_id)`.
The host authorizes the requesting caller, chooses the scope and registers a
trusted issuer. The issuer receives the scope, issue time and requested TTL and
returns `IssuedHeaders(headers, expires_at)` with a provider-issued absolute
expiry in Unix seconds. `ticket.headers_for(scope)` validates the full scope and
the earlier of the requested and provider expiry before returning a fresh copy.
The host must send the headers only to that scope's endpoint. Each issuance
calls its signer independently. `expires_at` governs access through the Python
object. `provider_expires_at` reports the issuer's credential expiry. The
issuer must obtain a genuinely time-limited credential. A copied bearer token
retains its provider permissions and lifetime independently of the ticket's
local scope and deadline. The library cannot verify the expiry or provenance
of arbitrary credentials supplied by a custom issuer.

`DashScopeTokenIssuer(scope, exchange_url, master_key_supplier)` performs the
documented POST exchange, disallows redirects, accepts a temporary `st-` token
and provider expiry, and rejects an echoed master key. Pass a regional workspace
token endpoint. On a loopback exchange and resource service, a copied token was
rejected after issuer-side expiry. No cloud STS was contacted. DashScope token
authority inherits the issuing key's permissions. [Model Studio temporary API
keys](https://www.alibabacloud.com/help/en/model-studio/generate-temporary-api-key)

`TencentTc3Signer(...).signed_request(json_bytes)` produces a server-side,
request-specific TC3 signature over the exact body, root path, service host,
content type and action, using the UTC date and request timestamp. The SDK
returns a prepared HTTP request carrying the public key ID and signature.
The secret remains in the host's key supplier. An offline vector matches the
Java TC3 implementation byte for byte. Actual timestamp rejection is governed
by Tencent's verification window. [Tencent signature
parameters](https://intl.cloud.tencent.com/zh/document/product/1021/34192)

## Realtime voice

Install `atlas-richie-ai[voice]` and import `open_voice_session` from
`atlas_richie.ai.realtime`. Pass a valid ticket and its registered
`voice-chat` scope (vendor `dashscope` or `zhipu`). Set the scope's endpoint
to the complete WebSocket URL, including any model query required by the
provider. Bearer credentials travel in the opening handshake header. Open the
session as a context manager, call `send_pcm` for PCM16 mono input frames,
`interrupt` to cancel, and consume `events()` until session close. Reading is
synchronous and applies receive-side backpressure. Local WebSocket tests verify
both vendors' session shapes, audio framing, cancellation and returned events.
No vendor service has been contacted yet. `components/ai/tests/test_vendor_live.py`
opens one real session with a bounded wait; see
[Vendor cloud acceptance](#vendor-cloud-acceptance).

The host supplies the authorized scope, workspace URL, secret lookup and
microphone PCM16 bytes for a DashScope conversation.

```python
from atlas_richie.ai import DashScopeTokenIssuer, VoiceStsService
from atlas_richie.ai.realtime import open_voice_session

def speak(scope, workspace_token_url, read_master_key, microphone_pcm):
    issuer = DashScopeTokenIssuer(scope, workspace_token_url, read_master_key)
    ticket = VoiceStsService({scope: issuer}).issue(scope, ttl=60)
    with open_voice_session(ticket, scope) as session:
        session.send_pcm(microphone_pcm)
        for event in session.events():
            if event.kind in {"transcript_final", "session_end", "error"}:
                return event
```

## Call timeouts

Model calls use the timeout budget of the `HttpClient` the host supplies. Give
one endpoint its own budget with `ModelEndpoint(base_url, model, ..., timeout=HttpTimeout(...))`;
it applies to synchronous calls, SSE streams, pooled credentials, multipart
uploads and tool callbacks. A per-request budget replaces the whole client
budget, so pass every phase you need: `HttpTimeout(connect=5, read=600)` means
connect 5s, read 600s, write 20s and pool 5s (the component defaults), not the
host client's values. Leave `timeout` unset to keep the client defaults.

`DashScopeTokenIssuer(scope, exchange_url, master_key, timeout=...)` applies the
same budget to the temporary-token exchange, which otherwise uses the
component-owned default client. `open_voice_session(ticket, scope, ...,
open_timeout=10, close_timeout=3)` bounds the WebSocket opening and closing
handshakes; both values must be finite and positive.

## Vendor cloud acceptance

`components/ai/tests/test_vendor_live.py` runs one selected paid capability
against a real vendor. Each test skips unless `ATLAS_AI_LIVE_CAPABILITY` names
it and fails when the selected capability is missing settings, so a checkout
without vendor credentials stays green. Credentials are read from the
environment only; no test prints a key, token or ticket header.

| Capability | `ATLAS_AI_LIVE_CAPABILITY` | Required settings |
| --- | --- | --- |
| Chat and streaming | `chat` | `ATLAS_AI_LIVE_BASE_URL`, `ATLAS_AI_LIVE_API_KEY`, `ATLAS_AI_LIVE_CHAT_MODEL` |
| Image generation | `image` | `ATLAS_AI_LIVE_BASE_URL`, `ATLAS_AI_LIVE_API_KEY`, `ATLAS_AI_LIVE_IMAGE_MODEL` |
| Speech synthesis | `speech` | `ATLAS_AI_LIVE_BASE_URL`, `ATLAS_AI_LIVE_API_KEY`, `ATLAS_AI_LIVE_SPEECH_MODEL`, `ATLAS_AI_LIVE_SPEECH_VOICE` |
| Transcription | `transcription` | `ATLAS_AI_LIVE_BASE_URL`, `ATLAS_AI_LIVE_API_KEY`, `ATLAS_AI_LIVE_TRANSCRIPTION_MODEL`, `ATLAS_AI_LIVE_AUDIO_FILE` |
| Realtime voice | `voice` | `ATLAS_AI_LIVE_VOICE_VENDOR`, `ATLAS_AI_LIVE_VOICE_ENDPOINT`, `ATLAS_AI_LIVE_VOICE_MODEL`, `ATLAS_AI_LIVE_VOICE_PCM`, plus `ATLAS_AI_LIVE_VOICE_TOKEN_URL` with `ATLAS_AI_LIVE_VOICE_MASTER_KEY` or `ATLAS_AI_LIVE_VOICE_BEARER` |
| DashScope temporary token | `token` | `ATLAS_AI_LIVE_DASHSCOPE_TOKEN_URL`, `ATLAS_AI_LIVE_DASHSCOPE_MASTER_KEY` |

Optional settings refine what is asserted: `ATLAS_AI_LIVE_CHAT_PROMPT`,
`ATLAS_AI_LIVE_CHAT_EXPECTED_TEXT` (asserted inside both the synchronous and
the streamed answer), `ATLAS_AI_LIVE_IMAGE_PROMPT`,
`ATLAS_AI_LIVE_IMAGE_SIZE`, `ATLAS_AI_LIVE_SPEECH_TEXT`,
`ATLAS_AI_LIVE_SPEECH_FORMAT`, `ATLAS_AI_LIVE_AUDIO_MEDIA_TYPE` (required for
an unknown audio suffix), `ATLAS_AI_LIVE_EXPECTED_TEXT` (asserted inside the
transcription), `ATLAS_AI_LIVE_VOICE_NAME`, `ATLAS_AI_LIVE_VOICE_TIMEOUT`
(seconds, default 30) and `ATLAS_AI_LIVE_DASHSCOPE_TTL` (seconds, default 60).
`ATLAS_AI_LIVE_TIMEOUT` (seconds) applies one uniform per-request budget to every
HTTP model call and to the token exchange, while
`ATLAS_AI_LIVE_VOICE_OPEN_TIMEOUT` (default 10) and
`ATLAS_AI_LIVE_VOICE_CLOSE_TIMEOUT` (default 3) bound the voice handshakes; see
[Call timeouts](#call-timeouts).
Setting `ATLAS_AI_LIVE_CHAT_MODEL` extends the token test: the issued temporary
token must then be accepted by a real `chat/completions` call.

```bash
ATLAS_AI_LIVE_CAPABILITY=token \
ATLAS_AI_LIVE_DASHSCOPE_TOKEN_URL="https://<workspace>.<region>.maas.aliyuncs.com/api/v1/tokens" \
ATLAS_AI_LIVE_DASHSCOPE_MASTER_KEY="$DASHSCOPE_API_KEY" \
python -m pytest components/ai/tests/test_vendor_live.py -q
```

What the vendor documentation establishes, and what it does not:

- The Model Studio temporary-key page documents
  `POST https://{WorkspaceId}.<region>.maas.aliyuncs.com/api/v1/tokens?expire_in_seconds=<1..1800>`
  with `Authorization: Bearer <API key>` and a `{"token": "st-…", "expires_at": <unix seconds>}`
  response, and asks callers to migrate off the shared `dashscope.aliyuncs.com`
  domain. `DashScopeTokenIssuer` accepts both host forms, appends
  `expire_in_seconds` itself and rejects an echoed master key.
- The realtime page documents `wss://{WorkspaceId}.<region>.maas.aliyuncs.com/api-ws/v1/realtime?model=<model>`
  with bearer authentication, which matches the handshake `open_voice_session`
  performs. The same page requires VAD mode to set
  `session.turn_detection.type` and Manual mode to send
  `input_audio_buffer.commit` before `response.create`. The component sends
  neither, so a vendor may answer nothing. The live test therefore bounds the
  wait, closes the session and reports the received event kinds instead of
  hanging; a silent vendor is a component gap, not something to paper over.
- The compatible-mode pages read so far document `chat/completions` only. No
  page read confirms that a vendor serves `images/generations`, `audio/speech`
  or `audio/transcriptions` on an OpenAI-compatible base URL, so the media
  capabilities stay endpoint-driven and each one is accepted separately.

Chat and streaming were accepted against Volcano Ark on 2026-12-08
(`https://ark.cn-beijing.volces.com/api/v3`, model `doubao-seed-2-0-lite-260428`):
the synchronous call returned text and the SSE stream ended with `[DONE]`. The
image, speech, transcription, realtime voice and temporary-token capabilities
have not been accepted against any vendor service.

Run `python -m pytest components/ai/tests/test_vendor_auth.py
components/ai/tests/test_realtime.py` from the checkout with the AI test extra
installed. These tests use loopback services and explicitly supplied test keys.
