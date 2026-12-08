"""Preserve scalar versus array ACL semantics in Qdrant's multivalued payload."""

import math

from atlas_richie.vector_core.payload import scalar_token
from atlas_richie.vector_core.filters import And, ContainsAny, Eq, Exists, In, Not, Or, Range


def _field(name: str) -> str:
    # Payload path syntax has reserved characters. Encode literal metadata keys.
    return "f" + name.encode("utf-8").hex()


def indexed_fields(metadata):
    fields = {}
    for name, value in metadata.items():
        key = _field(name)
        entry = {"present": True}
        if isinstance(value, (list, tuple)):
            entry["members"] = [scalar_token(item) for item in value if type(item) in (str, int, float, bool)]
        elif type(value) in (str, int, float, bool):
            entry["scalar"] = scalar_token(value)
            if type(value) in (int, float):
                entry["number"] = value
        fields[key] = entry
    return fields


def compile_filter(node):
    match node:
        case And(filters=children):
            return {"must": [compile_filter(child) for child in children]}
        case Or(filters=children):
            return {"should": [compile_filter(child) for child in children]}
        case Not(filter=child):
            return {"must_not": [compile_filter(child)]}
        case Eq(field=name, value=value):
            suffix, condition = "scalar", {"match": {"value": scalar_token(value)}}
        case In(field=name, values=values):
            suffix, condition = "scalar", {"match": {"any": [scalar_token(v) for v in values]}}
        case ContainsAny(field=name, values=values):
            suffix, condition = "members", {"match": {"any": [scalar_token(v) for v in values]}}
        case Range(field=name, greater_than_or_equal=lo, less_than_or_equal=hi):
            bounds = {key: val for key, val in (("gte", lo), ("lte", hi)) if val is not None}
            if not bounds or any(type(v) not in (int, float) or not math.isfinite(v) for v in bounds.values()):
                raise ValueError("range requires finite numeric bounds")
            suffix, condition = "number", {"range": bounds}
        case Exists(field=name):
            suffix, condition = "present", {"match": {"value": True}}
        case _:
            raise ValueError("unsupported metadata filter")
    return {"key": f"fields.{_field(name)}.{suffix}", **condition}
