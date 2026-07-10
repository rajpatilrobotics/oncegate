"""Deterministic JSON serialization and fingerprints for OnceGate.

The canonical representation deliberately uses only behavior provided by the
Python standard library: recursively sorted object keys, compact separators,
UTF-8 output, and finite JSON numbers.  Array order remains significant.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping, Sequence
from typing import Final

MAX_CANONICAL_BYTES: Final = 16 * 1024


class CanonicalizationError(ValueError):
    """Raised when a value cannot be represented as canonical JSON."""


class CanonicalPayloadTooLarge(CanonicalizationError):
    """Raised when canonical JSON exceeds its configured byte limit."""

    def __init__(self, *, actual_bytes: int, max_bytes: int) -> None:
        self.actual_bytes = actual_bytes
        self.max_bytes = max_bytes
        super().__init__(f"Canonical JSON is {actual_bytes} bytes; the limit is {max_bytes} bytes.")


def _validate_json_value(value: object, active_containers: set[int]) -> None:
    """Reject values outside the JSON data model and non-finite numbers."""

    if value is None or isinstance(value, (str, bool, int)):
        return

    if isinstance(value, float):
        if not math.isfinite(value):
            raise CanonicalizationError("JSON numbers must be finite.")
        return

    if isinstance(value, Mapping):
        container_id = id(value)
        if container_id in active_containers:
            raise CanonicalizationError("Circular JSON structures are not supported.")

        active_containers.add(container_id)
        try:
            for key, item in value.items():
                if not isinstance(key, str):
                    raise CanonicalizationError("JSON object keys must be strings.")
                _validate_json_value(item, active_containers)
        finally:
            active_containers.remove(container_id)
        return

    # Strings are sequences too, so this check must follow the scalar checks.
    # Tuples are rejected: accepting them would silently normalize a non-JSON
    # Python value into a JSON array.
    if isinstance(value, list):
        container_id = id(value)
        if container_id in active_containers:
            raise CanonicalizationError("Circular JSON structures are not supported.")

        active_containers.add(container_id)
        try:
            for item in value:
                _validate_json_value(item, active_containers)
        finally:
            active_containers.remove(container_id)
        return

    if isinstance(value, Sequence):
        raise CanonicalizationError("Only JSON arrays represented as lists are supported.")

    raise CanonicalizationError(f"Unsupported JSON value type: {type(value).__name__}.")


def canonical_bytes(
    value: object,
    max_bytes: int | None = MAX_CANONICAL_BYTES,
) -> bytes:
    """Return deterministic UTF-8 JSON bytes for *value*.

    ``max_bytes=None`` disables the byte limit for wrapper objects used solely
    to calculate a digest.  User-provided ``intent`` and ``result`` objects are
    always checked separately against :data:`MAX_CANONICAL_BYTES`.
    """

    if max_bytes is not None and max_bytes < 0:
        raise ValueError("max_bytes must be non-negative or None.")

    try:
        _validate_json_value(value, set())
        encoded = json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
    except CanonicalizationError:
        raise
    except (RecursionError, TypeError, ValueError, UnicodeEncodeError) as exc:
        raise CanonicalizationError("The value cannot be represented as canonical JSON.") from exc

    if max_bytes is not None and len(encoded) > max_bytes:
        raise CanonicalPayloadTooLarge(actual_bytes=len(encoded), max_bytes=max_bytes)
    return encoded


def canonical_fingerprint(value: object) -> str:
    """Return the lowercase SHA-256 fingerprint of a JSON-compatible value."""

    digest = hashlib.sha256(canonical_bytes(value, max_bytes=None)).hexdigest()
    return f"sha256:{digest}"


def intent_fingerprint(action: str, intent: object) -> str:
    """Fingerprint exactly the action and intent that define an operation."""

    canonical_bytes(intent)
    return canonical_fingerprint({"action": action, "intent": intent})


def resolution_fingerprint(outcome: str, result: object) -> str:
    """Fingerprint an attempt resolution for idempotent retry comparison."""

    canonical_bytes(result)
    return canonical_fingerprint({"outcome": outcome, "result": result})
