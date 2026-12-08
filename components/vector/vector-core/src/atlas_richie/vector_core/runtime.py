"""Assemble named vector stores and own their connection lifetimes."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from contextlib import AbstractContextManager, ExitStack
from dataclasses import dataclass
from typing import Any, Literal, Self

from .engine import VectorStoreEngine
from .topology import VectorCapability, VectorStoreId


@dataclass(frozen=True, slots=True)
class VectorStoreDefinition:
    """Build one engine using the resource opened for its named connection."""

    store_id: str
    connection_id: str
    create: Callable[[Any], VectorStoreEngine]
    required: bool = True
    required_capabilities: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class VectorStoreStartupFailure:
    store_id: VectorStoreId
    phase: Literal["connection", "store_creation", "store_validation"]
    error_type: str


class VectorTopologyInitializationError(RuntimeError):
    def __init__(self, failure: VectorStoreStartupFailure) -> None:
        self.failure = failure
        super().__init__(
            f"vector store {failure.store_id} failed at {failure.phase} ({failure.error_type})"
        )


class _ConnectionRegistry:
    """Open each referenced connection at most once during bootstrap."""

    def __init__(
        self,
        factories: Mapping[str, Callable[[], AbstractContextManager[Any]]],
        resources: ExitStack,
    ) -> None:
        self._factories = factories
        self._resources = resources
        self._connections: dict[str, tuple[Any, ExitStack]] = {}
        self._errors: dict[str, Exception] = {}

    def open(self, name: str) -> Any:
        if name in self._errors:
            raise self._errors[name]
        if name not in self._connections:
            with ExitStack() as scope:
                try:
                    connection = scope.enter_context(self._factories[name]())
                except Exception as error:
                    self._errors[name] = error
                    raise
                owned = scope.pop_all()
                self._resources.callback(owned.close)
                self._connections[name] = connection, owned
        return self._connections[name][0]

    def close_unused(self, used: set[str]) -> None:
        for name, (_, scope) in reversed(self._connections.items()):
            if name not in used:
                scope.close()


class VectorTopologyRuntime:
    """A snapshot of the available stores and owner of their resources."""

    def __init__(
        self,
        stores: Mapping[VectorStoreId, VectorStoreEngine],
        failures: tuple[VectorStoreStartupFailure, ...],
        resources: ExitStack,
    ) -> None:
        self._stores = dict(stores)
        self._failures = failures
        self._resources = resources
        self._closed = False

    @classmethod
    def start(
        cls,
        *,
        connections: Mapping[str, Callable[[], AbstractContextManager[Any]]],
        stores: Iterable[VectorStoreDefinition],
    ) -> Self:
        """Validate wiring, then open connections and assemble stores in input order."""
        factories = dict(connections)
        for name in factories:
            VectorStoreId.of(name)
        definitions: dict[VectorStoreId, VectorStoreDefinition] = {}
        for definition in stores:
            store_id = VectorStoreId.of(definition.store_id)
            if store_id in definitions:
                raise ValueError(f"duplicate vector store id: {store_id}")
            if definition.connection_id not in factories:
                raise ValueError(f"unknown connection for vector store {store_id}")
            for capability in definition.required_capabilities:
                VectorCapability.from_id(capability)
            definitions[store_id] = definition

        ready: dict[VectorStoreId, VectorStoreEngine] = {}
        failures: list[VectorStoreStartupFailure] = []
        used: set[str] = set()
        with ExitStack() as resources, ExitStack() as engines:
            registry = _ConnectionRegistry(factories, resources)
            for store_id, definition in definitions.items():
                phase: Literal["connection", "store_creation", "store_validation"] = (
                    "connection"
                )
                with ExitStack() as candidate:
                    try:
                        connection = registry.open(definition.connection_id)
                        phase = "store_creation"
                        engine = definition.create(connection)
                        candidate.callback(engine.close)
                        phase = "store_validation"
                        if engine.store_id != store_id:
                            raise ValueError(
                                "engine store id does not match its definition"
                            )
                        engine.capabilities().require_all(
                            store_id, definition.required_capabilities
                        )
                    except Exception as error:  # noqa: BLE001 - adapter boundary
                        failure = VectorStoreStartupFailure(
                            store_id, phase, type(error).__name__
                        )
                        if definition.required:
                            raise VectorTopologyInitializationError(failure) from None
                        failures.append(failure)
                        continue
                    engines.callback(candidate.pop_all().close)
                ready[store_id] = engine
                used.add(definition.connection_id)
            registry.close_unused(used)
            resources.callback(engines.pop_all().close)
            return cls(ready, tuple(failures), resources.pop_all())

    @property
    def degraded_stores(self) -> tuple[VectorStoreStartupFailure, ...]:
        return self._failures

    def store_ids(self) -> tuple[VectorStoreId, ...]:
        return tuple(self._stores)

    def require_store(self, store_id: str | VectorStoreId) -> VectorStoreEngine:
        if self._closed:
            raise RuntimeError("vector topology is closed")
        key = VectorStoreId.of(store_id) if isinstance(store_id, str) else store_id
        return self._stores[key]

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._resources.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
