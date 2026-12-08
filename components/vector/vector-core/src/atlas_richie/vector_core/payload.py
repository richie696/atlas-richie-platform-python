"""JSON scalar identity and text payload mapping for document-oriented vector stores."""

import json

from .engine import VectorCapabilityMismatchError
from .model import TextContent


def scalar_token(value) -> str:
    if type(value) not in (str, int, float, bool):
        raise ValueError("expected a scalar string, number or boolean filter value")
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def text_payload(record):
    if not isinstance(record.content, TextContent):
        raise VectorCapabilityMismatchError("expected a text record with a precomputed vector")
    return dict(id=record.id, content=record.content.text, metadata=dict(record.metadata),
                tags=record.tags, source=record.source, status=record.status, namespace=record.namespace,
                created_at=record.created_at.isoformat(), updated_at=record.updated_at.isoformat())


def _token(name, kind, value):
    from hashlib import sha256
    parts = [name, kind, scalar_token(value)]
    return sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()


def metadata_tokens(metadata):
    """Flatten metadata into typed exact-match tokens for inverted-index backends."""
    result = []
    for name, value in metadata.items():
        result.append(_token(name, "present", True))
        if isinstance(value, (list, tuple)):
            result.extend(_token(name, "member", item) for item in value if type(item) in (int, float, str, bool))
        elif type(value) in (int, float, str, bool):
            result.append(_token(name, "scalar", value))
    return result


def predicate_tokens(node):
    """Tokens for one leaf. Compound predicates retain provider-specific boolean semantics."""
    from .filters import ContainsAny, Eq, Exists, In
    match node:
        case Eq(field=name, value=value):
            values, kind = (value,), "scalar"
        case In(field=name, values=values):
            kind = "scalar"
        case ContainsAny(field=name, values=values):
            kind = "member"
        case Exists(field=name):
            values, kind = (True,), "present"
        case _:
            raise VectorCapabilityMismatchError("unsupported metadata predicate")
    return [_token(name, kind, value) for value in values]


def checked_vector(values, dimension):
    import math
    if values is None or len(values) != dimension or not all(map(math.isfinite, values)):
        raise ValueError("expected a finite vector of the configured dimension")
    return list(values)


def require_cosine_options(resolved):
    from .query import VectorConsistencyPreference
    from .topology import VectorScoreThresholdKind
    if (resolved.provider_options or resolved.threshold_kind != VectorScoreThresholdKind.NORMALIZED_RELEVANCE
            or resolved.consistency != VectorConsistencyPreference.PROVIDER_DEFAULT):
        raise VectorCapabilityMismatchError("unsupported dense cosine search options")


def text_hit(payload, score, vector=None):
    from .model import VectorSearchResult
    return VectorSearchResult(**{**payload, "tags": tuple(payload["tags"]) if payload.get("tags") is not None else None},
                              score=max(0., min(1., score)), vector=tuple(vector) if vector is not None else None)


def token_filter_capabilities(operators):
    from .topology import VectorCapability, VectorCapabilityDescriptor, VectorStoreCapabilities
    descriptors = [VectorCapabilityDescriptor.supported(c) for c in (
        VectorCapability.CANDIDATE_VECTOR, VectorCapability.PRECOMPUTED_VECTOR, VectorCapability.SCORE_STAGES)]
    descriptors.extend(VectorCapabilityDescriptor(c, "1.0", constraints={
        "filter-stage": "provider-recall", "operators": operators,
    }) for c in (VectorCapability.ACL_FILTER, VectorCapability.NATIVE_FILTER))
    return VectorStoreCapabilities(descriptors)
