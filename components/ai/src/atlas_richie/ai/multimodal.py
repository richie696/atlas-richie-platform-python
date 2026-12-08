"""Compatible HTTP image generation, speech synthesis and audio transcription."""

import base64
from collections.abc import Mapping
from dataclasses import dataclass

from atlas_richie.http import HttpClient, MultipartPart

from .endpoint import CredentialScope, ModelEndpoint, ModelProtocolError, check_model_scopes


@dataclass(frozen=True, slots=True)
class GeneratedImage:
    content: bytes | None = None
    url: str | None = None


class MultimodalService:
    """Select each capability's configured endpoint by business name."""

    def __init__(self, http: HttpClient, *, images: Mapping[str, ModelEndpoint] | None = None,
                 speech: Mapping[str, ModelEndpoint] | None = None,
                 transcription: Mapping[str, ModelEndpoint] | None = None,
                 credential_scope: CredentialScope | None = None):
        self._http = http
        self._images = dict(images or {})
        self._speech = dict(speech or {})
        self._transcription = dict(transcription or {})
        for models in (self._images, self._speech, self._transcription):
            check_model_scopes(models.values(), credential_scope)

    def generate_image(self, name: str, prompt: str, *, size: str | None = None) -> tuple[GeneratedImage, ...]:
        body = {"prompt": prompt}
        if size is not None:
            body["size"] = size
        with self._images[name].open(self._http, "images/generations", body=body) as response:
            data = response.json()
        try:
            images = []
            for row in data["data"]:
                if value := row.get("b64_json"):
                    images.append(GeneratedImage(content=base64.b64decode(value, validate=True)))
                elif isinstance(row.get("url"), str) and row["url"]:
                    images.append(GeneratedImage(url=row["url"]))
                else:
                    raise ValueError
            if not images:
                raise ValueError
            return tuple(images)
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            raise ModelProtocolError("invalid image generation response") from exc

    def synthesize(self, name: str, text: str, *, voice: str, output_format: str = "mp3") -> bytes:
        body = {"input": text, "voice": voice, "response_format": output_format}
        with self._speech[name].open(self._http, "audio/speech", body=body) as response:
            content_type = next((v for k, v in response.headers.items() if k.lower() == "content-type"), "")
            media_type = content_type.partition(";")[0].strip().lower()
            if not response.body or not (media_type.startswith("audio/") or media_type == "application/octet-stream"):
                raise ModelProtocolError("expected a binary speech response")
            return response.body

    def transcribe(self, name: str, audio: bytes, *, filename: str, media_type: str) -> str:
        part = MultipartPart("file", audio, filename=filename, media_type=media_type)
        with self._transcription[name].open(self._http, "audio/transcriptions", parts=[part]) as response:
            data = response.json()
        if not isinstance(data, dict) or not isinstance(data.get("text"), str):
            raise ModelProtocolError("invalid transcription response")
        return data["text"]
