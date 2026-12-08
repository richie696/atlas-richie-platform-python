"""Run one selected paid vendor capability using its explicit AI-only test credentials.

Every test skips unless `ATLAS_AI_LIVE_CAPABILITY` names it, and fails when the
selected capability is missing its settings. Credentials are read from the
environment only; no test prints a credential, token or ticket header.

Base URLs, model names and voices stay environment-driven because vendor
documentation decides which resources a given endpoint serves. The DashScope
temporary-token contract and the DashScope realtime WebSocket address and
bearer authentication were read from the official Model Studio documentation;
the compatible-mode pages read so far document `chat/completions` only, so the
media capabilities here accept any endpoint that serves the OpenAI-compatible
`images/generations`, `audio/speech` and `audio/transcriptions` resources.
"""

import os
from contextlib import closing
from pathlib import Path
from threading import Event, Thread

import pytest

from atlas_richie.ai import (ChatRequest, ChatService, DashScopeTokenIssuer, IssuedHeaders, ModelEndpoint,
                            MultimodalService, StsScope, VoiceStsService)
from atlas_richie.ai.realtime import open_voice_session
from atlas_richie.http import HttpClient, HttpRequest, HttpTimeout

CAPABILITIES = ("chat", "image", "speech", "transcription", "voice", "token")
MEDIA_SLOTS = {"image": "images", "speech": "speech", "transcription": "transcription"}
AUDIO_MEDIA_TYPES = {".wav": "audio/wav", ".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".flac": "audio/flac",
                     ".ogg": "audio/ogg"}
VOICE_VENDORS = ("dashscope", "zhipu")
# The vendor documentation appends 16-bit mono PCM input in 3200-byte frames.
PCM_CHUNK = 3200


def _select(capability):
    selected = os.getenv("ATLAS_AI_LIVE_CAPABILITY")
    if selected and selected not in CAPABILITIES:
        pytest.fail("ATLAS_AI_LIVE_CAPABILITY must name one documented capability")
    if capability != selected:
        pytest.skip("select an authorized AI capability with ATLAS_AI_LIVE_CAPABILITY")


def _require(*names):
    missing = [name for name in names if not os.getenv(name)]
    if missing:
        pytest.fail("missing selected capability test settings: " + ", ".join(missing))
    return tuple(os.environ[name] for name in names)


def _budget():
    """One uniform per-request budget in seconds, or None to keep the HTTP client defaults."""
    seconds = os.getenv("ATLAS_AI_LIVE_TIMEOUT")
    if not seconds:
        return None
    value = float(seconds)
    if not value > 0:
        pytest.fail("ATLAS_AI_LIVE_TIMEOUT must be a positive number of seconds")
    return HttpTimeout(connect=value, read=value, write=value, pool=value)


@pytest.mark.e2e
def test_vendor_chat_and_stream():
    _select("chat")
    base_url, api_key, model = _require("ATLAS_AI_LIVE_BASE_URL", "ATLAS_AI_LIVE_API_KEY",
                                        "ATLAS_AI_LIVE_CHAT_MODEL")
    prompt = os.getenv("ATLAS_AI_LIVE_CHAT_PROMPT", "用一句话说明法国的首都是哪里。")
    expected = os.getenv("ATLAS_AI_LIVE_CHAT_EXPECTED_TEXT")
    endpoint = ModelEndpoint(base_url, model, api_key=api_key, timeout=_budget())
    with HttpClient() as http:
        chat = ChatService(http, {"live": endpoint}, default="live")
        result = chat.call(ChatRequest([{"role": "user", "content": prompt}]))
        assert result.model == "live" and result.content.strip(), "expected a non-empty text completion"
        # The component raises unless the vendor stream ends with the SSE [DONE] marker.
        with closing(chat.stream(ChatRequest([{"role": "user", "content": prompt}]))) as chunks:
            streamed = "".join(chunks)
        assert streamed.strip(), "expected non-empty streamed text"
        if expected:
            assert expected.casefold() in result.content.casefold()
            assert expected.casefold() in streamed.casefold()


@pytest.mark.e2e
@pytest.mark.parametrize("capability", MEDIA_SLOTS)
def test_vendor_media_capability(capability):
    _select(capability)
    base_url, api_key = _require("ATLAS_AI_LIVE_BASE_URL", "ATLAS_AI_LIVE_API_KEY")
    model = _require(f"ATLAS_AI_LIVE_{capability.upper()}_MODEL")[0]
    endpoint = ModelEndpoint(base_url, model, api_key=api_key, timeout=_budget())
    with HttpClient() as http:
        media = MultimodalService(http, **{MEDIA_SLOTS[capability]: {"live": endpoint}})
        if capability == "image":
            prompt = os.getenv("ATLAS_AI_LIVE_IMAGE_PROMPT", "a single red square on a white background")
            images = media.generate_image("live", prompt, size=os.getenv("ATLAS_AI_LIVE_IMAGE_SIZE"))
            assert images and all(image.content or image.url for image in images)
        elif capability == "speech":
            voice = _require("ATLAS_AI_LIVE_SPEECH_VOICE")[0]
            text = os.getenv("ATLAS_AI_LIVE_SPEECH_TEXT", "Atlas Richie live acceptance.")
            audio = media.synthesize("live", text, voice=voice,
                                     output_format=os.getenv("ATLAS_AI_LIVE_SPEECH_FORMAT", "mp3"))
            assert audio
        else:
            path = Path(_require("ATLAS_AI_LIVE_AUDIO_FILE")[0])
            media_type = os.getenv("ATLAS_AI_LIVE_AUDIO_MEDIA_TYPE") or AUDIO_MEDIA_TYPES.get(path.suffix.lower())
            if media_type is None:
                pytest.fail("set ATLAS_AI_LIVE_AUDIO_MEDIA_TYPE for " + (path.suffix or "a suffixless file"))
            text = media.transcribe("live", path.read_bytes(), filename=path.name, media_type=media_type)
            assert text.strip()
            expected = os.getenv("ATLAS_AI_LIVE_EXPECTED_TEXT")
            if expected:
                assert expected.casefold() in text.casefold()


@pytest.mark.e2e
@pytest.mark.parametrize("vendor", VOICE_VENDORS)
def test_vendor_voice_session(vendor):
    _select("voice")
    selected_vendor = _require("ATLAS_AI_LIVE_VOICE_VENDOR")[0]
    if selected_vendor not in VOICE_VENDORS:
        pytest.fail("ATLAS_AI_LIVE_VOICE_VENDOR must name one documented vendor")
    if vendor != selected_vendor:
        pytest.skip("the selected voice vendor is the other parametrization")
    endpoint, model, pcm_path = _require("ATLAS_AI_LIVE_VOICE_ENDPOINT", "ATLAS_AI_LIVE_VOICE_MODEL",
                                         "ATLAS_AI_LIVE_VOICE_PCM")
    scope = StsScope("live-voice", vendor, "voice-chat", model, endpoint)
    token_url = os.getenv("ATLAS_AI_LIVE_VOICE_TOKEN_URL")
    if token_url:
        if vendor != "dashscope":
            pytest.fail("ATLAS_AI_LIVE_VOICE_TOKEN_URL requires the dashscope vendor")
        master = _require("ATLAS_AI_LIVE_VOICE_MASTER_KEY")[0]
        signer = DashScopeTokenIssuer(scope, token_url, lambda: master, timeout=_budget())
    else:
        bearer = _require("ATLAS_AI_LIVE_VOICE_BEARER")[0]

        def signer(requested, issued_at, ttl):
            # A copied long-lived key verifies the handshake and inference only;
            # temporary-token issuance is accepted by test_dashscope_temporary_token.
            return IssuedHeaders({"Authorization": "Bearer " + bearer}, issued_at + ttl)

    ticket = VoiceStsService({scope: signer}).issue(scope, ttl=60)
    pcm = Path(pcm_path).read_bytes()
    assert pcm and len(pcm) % 2 == 0, "expected non-empty 16-bit mono PCM input"
    timeout = float(os.getenv("ATLAS_AI_LIVE_VOICE_TIMEOUT", "30"))
    events, failures, finished = [], [], Event()

    def consume(session):
        try:
            with closing(session.events()) as stream:
                for event in stream:
                    events.append(event)
                    if event.kind in ("audio_sentence_end", "session_end", "error"):
                        return
        except Exception as exc:  # the vendor closed the connection or sent an invalid frame
            failures.append(exc)
        finally:
            finished.set()

    open_timeout = float(os.getenv("ATLAS_AI_LIVE_VOICE_OPEN_TIMEOUT", "10"))
    close_timeout = float(os.getenv("ATLAS_AI_LIVE_VOICE_CLOSE_TIMEOUT", "3"))
    with open_voice_session(ticket, scope, voice=os.getenv("ATLAS_AI_LIVE_VOICE_NAME"),
                            open_timeout=open_timeout, close_timeout=close_timeout) as session:
        for offset in range(0, len(pcm), PCM_CHUNK):
            session.send_pcm(pcm[offset:offset + PCM_CHUNK])
        worker = Thread(target=consume, args=(session,), daemon=True)
        worker.start()
        # The component sends no input_audio_buffer.commit and no turn_detection, so a
        # vendor that needs either may answer nothing. Bound the wait and close instead.
        completed = finished.wait(timeout)
    worker.join(timeout=10)
    kinds = [event.kind for event in events]
    assert completed, (f"no vendor voice response within {timeout}s; received {kinds}. A vendor that requires "
                       "input_audio_buffer.commit or turn_detection cannot be driven by this component yet.")
    assert not failures, f"vendor voice session failed after {kinds}: {type(failures[0]).__name__}"
    assert "error" not in kinds, f"vendor reported a voice session error: {kinds}"
    assert "audio_chunk" in kinds, f"expected vendor audio output, received {kinds}"


@pytest.mark.e2e
def test_dashscope_temporary_token():
    _select("token")
    url, master = _require("ATLAS_AI_LIVE_DASHSCOPE_TOKEN_URL", "ATLAS_AI_LIVE_DASHSCOPE_MASTER_KEY")
    ttl = float(os.getenv("ATLAS_AI_LIVE_DASHSCOPE_TTL", "60"))
    # The exchange is verified on its own; no voice endpoint is opened with this scope.
    scope = StsScope("live-token", "dashscope", "voice-chat", "live-acceptance", "wss://live.invalid/realtime")
    issuer = DashScopeTokenIssuer(scope, url, lambda: master, timeout=_budget())
    ticket = VoiceStsService({scope: issuer}).issue(scope, ttl=ttl)
    headers = ticket.headers_for(scope)
    token = headers["Authorization"].removeprefix("Bearer ")
    assert token.startswith("st-") and master not in token and master not in repr(ticket)
    assert ticket.issued_at < ticket.expires_at <= ticket.issued_at + ttl
    assert ticket.provider_expires_at > ticket.issued_at
    chat_model = os.getenv("ATLAS_AI_LIVE_CHAT_MODEL")
    if chat_model:
        base_url = _require("ATLAS_AI_LIVE_BASE_URL")[0]
        request = HttpRequest.post(f"{base_url.rstrip('/')}/chat/completions", headers=headers).with_json(
            {"model": chat_model, "messages": [{"role": "user", "content": "ping"}], "max_tokens": 1})
        budget = _budget()
        if budget is not None:
            request = request.with_timeout(budget)
        with HttpClient() as http:
            data = http.send(request).require_success().json()
        assert isinstance(data.get("choices"), list) and data["choices"], "the temporary token was not accepted"
