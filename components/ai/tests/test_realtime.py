import base64
import json
from threading import Thread

import pytest
from websockets.sync.server import serve

from atlas_richie.ai import IssuedHeaders, StsScope, VoiceStsService
from atlas_richie.ai.realtime import open_voice_session


@pytest.mark.parametrize("vendor", ["dashscope", "zhipu"])
def test_realtime_voice_websocket_contract(vendor):
    frames = []

    def handler(socket):
        assert socket.request.headers["Authorization"] == "Bearer st-local-test"
        assert socket.request.path == "/realtime"
        frames.extend(json.loads(socket.recv(timeout=2)) for _ in range(3))
        socket.send(json.dumps({"type": "session.created"}))
        socket.send(json.dumps({"type": "response.audio.delta", "delta": base64.b64encode(b"pcm").decode()}))
        socket.send(json.dumps({"type": "response.text.delta", "delta": "hello"}))
        socket.send(json.dumps({"type": "response.done"}))

    with serve(handler, "127.0.0.1", 0) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            url = f"ws://127.0.0.1:{server.socket.getsockname()[1]}/realtime"
            scope = StsScope("voice-app", vendor, "voice-chat", "local-model", url)
            issuer = lambda *args: IssuedHeaders({"Authorization": "Bearer st-local-test"}, 130)
            ticket = VoiceStsService({scope: issuer}, clock=lambda: 100.).issue(scope)
            with open_voice_session(ticket, scope) as voice:
                voice.send_pcm(b"audio")
                voice.interrupt()
                events = list(voice.events())
            assert [event.kind for event in events] == ["audio_chunk", "transcript_partial", "audio_sentence_end", "session_end"]
            assert events[0].audio == b"pcm" and events[1].text == "hello"
            session_update, audio, cancel = frames
            assert session_update["session"]["model"] == "local-model"
            assert session_update["session"]["input_audio_format"] == "pcm16"
            assert session_update["session"]["modalities"] == (["text", "audio"] if vendor == "dashscope" else {"type": "audio"})
            assert audio["type"] == "input_audio_buffer.append" and base64.b64decode(audio["audio"]) == b"audio"
            assert cancel["type"] == "response.cancel"
        finally:
            server.shutdown()
            thread.join()
