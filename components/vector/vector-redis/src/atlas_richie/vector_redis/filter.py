"""Compile metadata predicates to Redis TAG filters with opaque, typed tokens."""

from atlas_richie.vector_core.filters import And, Not, Or
from atlas_richie.vector_core.payload import predicate_tokens


def compile_filter(node):
    match node:
        case And(filters=children):
            return "(" + " ".join(map(compile_filter, children)) + ")"
        case Or(filters=children):
            return "(" + "|".join(map(compile_filter, children)) + ")"
        case Not(filter=child):
            return "(-" + compile_filter(child) + ")"
        case _:
            return "@tags:{" + "|".join(predicate_tokens(node)) + "}"
