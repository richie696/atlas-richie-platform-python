"""Text chat and embedding clients for OpenAI-compatible model endpoints."""

import json
import math
from collections.abc import Iterator, Mapping, Sequence
from contextlib import closing, nullcontext
from dataclasses import dataclass
from types import MappingProxyType

from atlas_richie.http import HttpClient, HttpStatusError, HttpTransportError


from .circuit import ModelCircuitBreaker, ModelCircuitOpen, ModelCircuitPolicy
from .endpoint import (ApiKeyPool, CredentialScope, CredentialUnavailable, ModelEndpoint, ModelProtocolError,
                       ScopedKeyPools, check_model_scopes)
from .multimodal import GeneratedImage, MultimodalService
from .sts import IssuedHeaders, StsScope, StsTicket, VoiceStsService
from .tools import ToolCallback, ToolExecutionError, ToolRegistry
from .vendors import DashScopeTokenIssuer, TencentTc3Signer


@dataclass(frozen=True, slots=True)
class ChatRequest:
    messages: Sequence[Mapping[str, object]]
    model: str | None = None
    scene: str | None = None
    fallbacks: Sequence[str] = ()
    temperature: float | None = None
    max_tokens: int | None = None
    tool_names: Sequence[str] = ()

    def payload(self, stream: bool) -> dict:
        if not self.messages:
            raise ValueError("chat requires at least one message")
        body = {"messages": [dict(message) for message in self.messages], "stream": stream}
        if self.temperature is not None:
            body["temperature"] = self.temperature
        if self.max_tokens is not None:
            body["max_tokens"] = self.max_tokens
        return body


@dataclass(frozen=True, slots=True)
class ChatResponse:
    model: str
    content: str
    finish_reason: str | None
    usage: Mapping[str, int]


class ChatService:
    def __init__(
        self,
        http: HttpClient,
        models: Mapping[str, ModelEndpoint],
        *,
        default: str,
        scenes: Mapping[str, Sequence[str]] | None = None,
        fallbacks: Sequence[str] = (),
        credential_scope: CredentialScope | None = None,
        circuit_policy: ModelCircuitPolicy | None = None,
        tool_registry: ToolRegistry | None = None,
    ):
        if default not in models:
            raise ValueError("default model is not registered")
        check_model_scopes(models.values(), credential_scope)
        self.http = http
        self.models = MappingProxyType(dict(models))
        self.default = default
        self.scenes = {name: tuple(chain) for name, chain in (scenes or {}).items()}
        self.fallbacks = tuple(fallbacks)
        self._breaker = ModelCircuitBreaker(circuit_policy) if circuit_policy is not None else None
        self._tools = tool_registry or ToolRegistry()

    def routes(self, request: ChatRequest) -> tuple[str, ...]:
        primary = (request.model,) if request.model else self.scenes.get(request.scene, ())
        candidates = (*(primary or (self.default,)), *request.fallbacks, *self.fallbacks)
        routes = tuple(dict.fromkeys(name for name in candidates if name in self.models))
        if not routes:
            raise ValueError("no registered chat model matches the request")
        return routes

    def is_model_available(self, name: str) -> bool:
        return name in self.models and (self._breaker is None or self._breaker.available(name))

    def _attempt(self, name: str):
        return self._breaker.attempt(name) if self._breaker is not None else nullcontext()

    def call(self, request: ChatRequest) -> ChatResponse:
        body = request.payload(False)
        tools = self._tools.conversation(request.tool_names)
        routes = self.routes(request)
        for index, name in enumerate(routes):
            try:
                with self._attempt(name):
                    return self._call_model(name, body, tools)
            except (HttpTransportError, HttpStatusError, CredentialUnavailable, ModelCircuitOpen) as exc:
                if (tools and tools.started) or index + 1 == len(routes) or not _retryable(exc):
                    raise
        raise AssertionError("empty model chain")

    def _call_model(self, name, body, tools):
        if tools is not None:
            data = tools.complete(self.models[name], self.http, body)
        else:
            with self.models[name].open(self.http, "chat/completions", body=body) as response:
                data = response.json()
        try:
            choice = data["choices"][0]
            if choice["message"].get("tool_calls") or choice.get("finish_reason") == "tool_calls":
                raise ToolExecutionError("model requested a tool outside the request allowlist")
            content = choice["message"]["content"]
            if not isinstance(content, str):
                raise TypeError
            return ChatResponse(name, content, choice.get("finish_reason"), dict(data.get("usage") or {}))
        except (KeyError, IndexError, TypeError, AttributeError, ValueError) as exc:
            raise ModelProtocolError("expected a text chat completion") from exc

    def stream(self, request: ChatRequest) -> Iterator[str]:
        body = request.payload(True)
        tools = self._tools.conversation(request.tool_names)
        routes = self.routes(request)
        for index, name in enumerate(routes):
            emitted = False
            try:
                with self._attempt(name):
                    stream = (tools.stream(self.models[name], self.http, body) if tools is not None
                              else self._stream_model(name, body))
                    with closing(stream):
                        for chunk in stream:
                            emitted = True
                            yield chunk
                    return
            except (HttpTransportError, HttpStatusError, CredentialUnavailable, ModelCircuitOpen) as exc:
                if emitted or (tools and tools.started) or index + 1 == len(routes) or not _retryable(exc):
                    raise

    def _stream_model(self, name, body):
        with self.models[name].open(self.http, "chat/completions", body=body, events=True) as events:
            for event in events:
                if not event.data:
                    continue
                if event.data == "[DONE]":
                    return
                chunk = _content_delta(event.data)
                if chunk:
                    yield chunk
        raise ModelProtocolError("chat stream ended before [DONE]")


def _retryable(exc: HttpTransportError | HttpStatusError | CredentialUnavailable | ModelCircuitOpen) -> bool:
    return isinstance(exc, (HttpTransportError, CredentialUnavailable, ModelCircuitOpen)) or exc.status_code == 429 or exc.status_code >= 500


def _content_delta(data: str) -> str | None:
    try:
        chunk = json.loads(data)
        choices = chunk["choices"]
        if choices == [] and "usage" in chunk:
            return None
        if choices[0]["delta"].get("tool_calls") or choices[0].get("finish_reason") == "tool_calls":
            raise ToolExecutionError("model requested a tool outside the request allowlist")
        content = choices[0]["delta"].get("content")
        if content is not None and not isinstance(content, str):
            raise TypeError
        return content
    except (ValueError, TypeError, KeyError, IndexError, AttributeError) as exc:
        raise ModelProtocolError("invalid chat stream chunk") from exc


class EmbeddingModel:
    def __init__(self, http: HttpClient, endpoint: ModelEndpoint, *, dimensions: int,
                 credential_scope: CredentialScope | None = None):
        if dimensions < 1:
            raise ValueError("expected positive embedding dimension")
        check_model_scopes([endpoint], credential_scope)
        self.http, self.endpoint = http, endpoint
        self._dimensions = dimensions

    def dimensions(self) -> int:
        return self._dimensions

    def embed(self, text: str) -> tuple[float, ...]:
        return tuple(self.embed_batch([text])[0])

    def embed_batch(self, texts: Sequence[str]) -> list[list[float]]:
        if isinstance(texts, str) or any(not isinstance(text, str) for text in texts):
            raise TypeError("expected a sequence of text inputs")
        if not texts:
            return []
        with self.endpoint.open(self.http, "embeddings", body={"input": list(texts)}) as response:
            data = response.json()
        try:
            rows = sorted(data["data"], key=lambda row: row["index"])
            if [row["index"] for row in rows] != list(range(len(texts))):
                raise ValueError
            vectors = [row["embedding"] for row in rows]
            if not all(isinstance(v, list) and v and len(v) == self._dimensions
                       and all(type(x) in (int, float) and math.isfinite(x) for x in v) for v in vectors):
                raise ValueError
            return vectors
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise ModelProtocolError("invalid embedding indices, dimensions or values") from exc
