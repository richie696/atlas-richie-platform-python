"""Synchronous PCM16 voice sessions for DashScope and Zhipu JSON WebSocket protocols."""

import base64
import json
import logging
import math
from contextlib import contextmanager
from dataclasses import dataclass, field
from urllib.parse import urlsplit
from uuid import uuid4

from websockets.sync.client import connect

from .endpoint import ModelProtocolError
from .sts import StsScope, StsTicket


@dataclass(frozen=True, slots=True)
class VoiceEvent:
    kind: str
    audio: bytes | None = field(default=None, repr=False)
    text: str | None = field(default=None, repr=False)


class VoiceSession:
    def __init__(self, socket, vendor):
        self._socket, self._vendor = socket, vendor

    def _send(self, kind, **fields):
        frame = {"type": kind, **fields}
        if self._vendor == "zhipu":
            frame["event_id"] = uuid4().hex
        self._socket.send(json.dumps(frame))

    def send_pcm(self, data: bytes) -> None:
        self._send("input_audio_buffer.append", audio=base64.b64encode(data).decode("ascii"))

    def interrupt(self) -> None:
        self._send("response.cancel")

    def events(self):
        for frame in self._socket:
            try:
                raw = json.loads(frame)
                kind = raw["type"]
                if kind == "response.audio.delta":
                    event = VoiceEvent("audio_chunk", audio=base64.b64decode(raw["delta"], validate=True))
                elif kind in ("response.audio.done", "response.done"):
                    event = VoiceEvent("audio_sentence_end")
                elif kind in ("response.text.delta", "response.text.done", "conversation.item.input_audio_transcription.completed"):
                    attribute = {"response.text.delta": "delta", "response.text.done": "text"}.get(kind, "transcript")
                    text = raw[attribute]
                    if not isinstance(text, str):
                        raise ValueError
                    event = VoiceEvent("transcript_partial" if attribute == "delta" else "transcript_final", text=text)
                elif kind == "input_audio_buffer.speech_started":
                    event = VoiceEvent("user_interrupted")
                elif kind == "error":
                    event = VoiceEvent("error")
                else:
                    continue
            except (TypeError, ValueError, KeyError):
                raise ModelProtocolError("invalid realtime voice frame") from None
            yield event
        yield VoiceEvent("session_end")


@contextmanager
def open_voice_session(ticket: StsTicket, scope: StsScope, *, voice=None, language="zh-CN",
                        open_timeout=10, close_timeout=3):
    if scope.vendor not in ("dashscope", "zhipu") or scope.auth_domain != "bearer" or scope.capability != "voice-chat":
        raise ValueError("unsupported realtime voice scope")
    if not all(isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value > 0
               for value in (open_timeout, close_timeout)):
        raise ValueError("realtime voice timeouts must be finite and positive")
    url = urlsplit(scope.endpoint)
    if not url.hostname or url.username is not None or url.password is not None or url.fragment:
        raise ValueError("invalid realtime voice endpoint")
    if url.scheme != "wss" and not (url.scheme == "ws" and url.hostname in {"127.0.0.1", "::1"}):
        raise ValueError("realtime voice credentials require a secure connection")
    headers = ticket.headers_for(scope)
    if len(headers) != 1 or not headers.get("Authorization", "").startswith("Bearer "):
        raise ValueError("realtime voice requires bearer authentication")
    session = {"model": scope.model, "input_audio_format": "pcm16", "output_audio_format": "pcm16"}
    if scope.vendor == "zhipu":
        session.update(modalities={"type": "audio"}, voice={"name": voice or "tongtong", "language": language},
                       turn_detection={"type": "server_vad"})
    else:
        session.update(modalities=["text", "audio"], voice=voice or "Cherry")
    # The WebSocket library's DEBUG handshake dump includes Authorization.
    # Supply a dedicated logger so application-wide DEBUG cannot print the ticket.
    transport_log = logging.Logger("atlas_richie.ai.voice.transport", logging.WARNING)
    with connect(scope.endpoint, additional_headers=headers, proxy=None, logger=transport_log,
                 open_timeout=open_timeout, close_timeout=close_timeout) as socket:
        conversation = VoiceSession(socket, scope.vendor)
        conversation._send("session.update", session=session)
        yield conversation
