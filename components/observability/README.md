# atlas-richie-observability

Create `Instrumentation(tracer, meter)` with the application's OpenTelemetry
providers. Wrap an ASGI app with `ObservabilityMiddleware`; use the
`operation(component, operation)` context manager around dependency calls.
Operation names should be stable, low-cardinality identifiers. Counters
and duration histograms record call outcomes. `inject_headers()` propagates
W3C context and the independent request ID. Attach `CorrelationFilter` to
a standard logging handler for request, trace and span IDs. Configure OTLP
export, sampling and SDK shutdown at the application boundary.

Use `operation(..., error_description="publish failed")` when a provider's
exceptions can contain payloads or credentials. The span receives only the
fixed error status. The original exception still propagates, and the operation
counter and duration histogram record the error independently of trace sampling.
