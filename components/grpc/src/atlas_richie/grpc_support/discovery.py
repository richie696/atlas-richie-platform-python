"""Acquire synchronous channels from an application's service registry."""

from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from threading import Lock

import grpc


@dataclass(frozen=True, slots=True)
class ServiceInstance:
    host: str
    port: int
    metadata: Mapping[str, str] = field(default_factory=dict)

    def grpc_target(self) -> str:
        port = self.port
        for name in ("grpc-port", "gRPC_port", "GRPC_port"):
            if name in self.metadata:
                try:
                    port = int(self.metadata[name])
                except (TypeError, ValueError):
                    port = self.port
                break
        if not self.host or not 0 < port <= 65535:
            raise ValueError("invalid registered service host or port")
        host = self.host
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        return f"{host}:{port}"


class DiscoveryChannels:
    """Resolve a fresh registry snapshot and balance channel acquisitions across instances."""

    def __init__(self, lookup: Callable[[str], Sequence[ServiceInstance]]):
        self.lookup = lookup
        self._next: dict[str, int] = {}
        self._lock = Lock()

    @contextmanager
    def open(
        self, service: str, *, credentials=None, options=()
    ) -> Iterator[grpc.Channel]:
        instances = tuple(self.lookup(service))
        if not instances:
            raise LookupError(f"no registered gRPC instances for {service}")
        with self._lock:
            index = self._next.get(service, 0) % len(instances)
            self._next[service] = index + 1
        target = instances[index].grpc_target()
        channel = (
            grpc.insecure_channel(target, options)
            if credentials is None
            else grpc.secure_channel(target, credentials, options)
        )
        with channel:
            yield channel


@dataclass
class _Connection:
    channel: grpc.Channel
    leases: int = 0
    retired: bool = False


class DiscoveredChannelPool:
    """Reuse a service's connections. Removed targets drain their outstanding leases."""

    def __init__(self, lookup, service, *, credentials=None, options=()):
        self._lookup = lookup
        self._service = service
        self._credentials = credentials
        self._options = tuple(options)
        self._connections: dict[str, _Connection] = {}
        self._targets: tuple[str, ...] = ()
        self._cursor = 0
        self._closed = False
        self._lock = Lock()
        self._refresh_lock = Lock()

    def refresh(self):
        with self._refresh_lock:
            targets = tuple(
                dict.fromkeys(i.grpc_target() for i in self._lookup(self._service))
            )
            with self._lock:
                if self._closed:
                    raise RuntimeError("channel pool is closed")
                self._targets = targets
                retired = [
                    self._connections.pop(t)
                    for t in tuple(self._connections)
                    if t not in targets
                ]
                idle = self._retire(retired)
        for channel in idle:
            channel.close()

    @staticmethod
    def _retire(connections):
        idle = []
        for connection in connections:
            connection.retired = True
            if not connection.leases:
                idle.append(connection.channel)
        return idle

    @contextmanager
    def open(self):
        self.refresh()
        with self._lock:
            if self._closed:
                raise RuntimeError("channel pool is closed")
            if not self._targets:
                raise LookupError(f"no registered gRPC instances for {self._service}")
            target = self._targets[self._cursor % len(self._targets)]
            self._cursor += 1
            connection = self._connections.get(target)
            if connection is None:
                channel = (
                    grpc.secure_channel(target, self._credentials, self._options)
                    if self._credentials is not None
                    else grpc.insecure_channel(target, self._options)
                )
                connection = self._connections[target] = _Connection(channel)
            connection.leases += 1
        try:
            yield connection.channel
        finally:
            with self._lock:
                connection.leases -= 1
                drained = connection.retired and not connection.leases
            if drained:
                connection.channel.close()

    def close(self):
        with self._lock:
            self._closed = True
            self._targets = ()
            idle = self._retire(self._connections.values())
            self._connections.clear()
        for channel in idle:
            channel.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        self.close()
