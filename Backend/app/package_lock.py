"""Comparison for Unity package locks, excluding Gamachine installation effects."""

import json
import re


PACKAGE_LOCK = "Packages/packages-lock.json"
MCP_PACKAGE_NAME = "com.coplaydev.unity-mcp"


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


def _package_entries(lock):
    packages = lock.get("dependencies") if isinstance(lock, dict) else None
    if not isinstance(packages, dict):
        return None
    for entry in packages.values():
        if not isinstance(entry, dict):
            return None
        depth = entry.get("depth")
        dependencies = entry.get("dependencies")
        if (not isinstance(depth, tuple) or not re.fullmatch(r"0|[1-9][0-9]*", depth[0])
                or not isinstance(dependencies, dict)
                or not all(isinstance(version, str) for version in dependencies.values())):
            return None
    return packages


def _has_embedded_mcp(packages):
    return packages.get(MCP_PACKAGE_NAME, {}).get("source") == "embedded"


def embedded_mcp_in_lock(data: bytes) -> bool:
    try:
        packages = _package_entries(_read_lock(data))
        return packages is not None and _has_embedded_mcp(packages)
    except (ValueError, RecursionError):
        return False


def _without_mcp(packages):
    if not _has_embedded_mcp(packages):
        return packages, set()

    closure = {MCP_PACKAGE_NAME}
    pending = [MCP_PACKAGE_NAME]
    while pending:
        name = pending.pop()
        children = (packages[name]["dependencies"].keys() & packages.keys()) - closure
        closure.update(children)
        pending.extend(children)

    remaining = {name: entry for name, entry in packages.items() if name != MCP_PACKAGE_NAME}
    candidates = {name for name in closure if name in remaining and remaining[name]["depth"] != ("0",)}
    # Children can become unreferenced after their last parent is removed.
    while candidates:
        referenced = {name for entry in remaining.values() for name in entry["dependencies"]}
        orphans = candidates - referenced
        if not orphans:
            break
        for name in orphans:
            del remaining[name]
        candidates.difference_update(orphans)
    return remaining, closure - {MCP_PACKAGE_NAME}


def package_locks_equal(left: bytes, right: bytes) -> bool:
    """Compare valid JSON, ignoring key order and the embedded Gamachine footprint."""
    try:
        a, b = _read_lock(left), _read_lock(right)
        if a == b:
            return True
        a_entries, b_entries = _package_entries(a), _package_entries(b)
        if a_entries is None or b_entries is None:
            return False
        a_entries, a_closure = _without_mcp(a_entries)
        b_entries, b_closure = _without_mcp(b_entries)
        shared = a_entries.keys() & b_entries.keys() & (a_closure | b_closure)
        for entries in (a_entries, b_entries):
            for name in shared:
                entries[name] = {key: value for key, value in entries[name].items() if key != "depth"}
        return (a | {"dependencies": a_entries}) == (b | {"dependencies": b_entries})
    except (ValueError, RecursionError):
        return False
