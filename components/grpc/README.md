# atlas-richie-grpc

Install `ServerInterceptor` on a synchronous grpcio server to authenticate
incoming metadata, expose the verified principal, apply Sentinel admission and
record OpenTelemetry spans and metrics across unary and streaming methods.
Supply callables for the application's credential and Sentinel policies.
Use `grpc.intercept_channel(channel, ClientInterceptor())` to forward trace and
request IDs. Configure TLS using grpcio channel and server credentials.

Bind the port first, then use `serving(server, register=..., unregister=...)`
to manage registration and graceful shutdown. Wrap the application's registry lookup in `DiscoveryChannels(lookup)`, returning
`ServiceInstance(host, port, metadata)` for each available server.
`with channels.open(service, credentials=tls) as channel:` acquires one channel
from a fresh snapshot, cycling through its instances on successive acquisitions.
Supply grpcio credentials for TLS. Port resolution recognizes Java registry
metadata keys `grpc-port`, `gRPC_port` and `GRPC_port` in that order and falls
back to the registration port when the metadata is absent or non-numeric.
Registry changes take effect on the next acquisition.

For repeated calls, keep a `DiscoveredChannelPool(lookup, service, credentials=...)`
and use `with pool.open() as channel:` per unit of work. Each acquisition
uses the current registry snapshot and reuses connections to active targets.
A registry watcher can call `pool.refresh()` on changes. When a target leaves,
its current leases may finish; release a lease after consuming its RPC streams.
Pool shutdown retires all remaining connections.

Pass `instrumentation=...` to `ClientInterceptor` for client-side telemetry.
Completion, cancellation and non-OK status are recorded for unary, future and
streaming calls. Calls propagate the client span's W3C context to the server.
