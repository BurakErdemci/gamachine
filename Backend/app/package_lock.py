"""Comparison for Unity package locks, whose object keys can be reordered."""

import json


PACKAGE_LOCK = "Packages/packages-lock.json"


def _read_lock(data: bytes):
    def reject_constant(value):
        raise ValueError(f"Invalid JSON constant: {value}")

    def unique_object(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("Duplicate JSON object key")
        return obj

    # Keep number spellings distinct from strings, booleans and other numbers.
    def number(value):
        return (value,)

    return json.loads(data, parse_int=number, parse_float=number,
                      parse_constant=reject_constant, object_pairs_hook=unique_object)


def package_locks_equal(left: bytes, right: bytes) -> bool:
    """Compare valid JSON, ignoring object key order and whitespace."""
    try:
        return _read_lock(left) == _read_lock(right)
    except (ValueError, RecursionError):
        return False
