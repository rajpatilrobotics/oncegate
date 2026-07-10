"""Contract tests for deterministic JSON and OnceGate fingerprints."""

from __future__ import annotations

import json
import unicodedata

import pytest

from src.oncegate.canonical import (
    MAX_CANONICAL_BYTES,
    CanonicalizationError,
    CanonicalPayloadTooLarge,
    canonical_bytes,
    canonical_fingerprint,
    intent_fingerprint,
    resolution_fingerprint,
)


def test_canonical_bytes_sort_keys_recursively_and_keep_arrays_ordered() -> None:
    value = {
        "z": [{"b": 2, "a": 1}, "second"],
        "a": {"d": 4, "c": 3},
    }

    assert canonical_bytes(value) == b'{"a":{"c":3,"d":4},"z":[{"a":1,"b":2},"second"]}'


def test_known_intent_fingerprint_vector() -> None:
    intent = {
        "amount_cents": 12500,
        "currency": "USD",
        "invoice_id": "INV-1042",
    }

    assert intent_fingerprint("send_invoice", intent) == (
        "sha256:283fb6621e8634fe47c8940f0005474049970a61d061eb70b9c4d8f63054505b"
    )


def test_reordered_objects_have_identical_fingerprints() -> None:
    left = {"outer": {"b": 2, "a": 1}, "items": [{"y": 2, "x": 1}]}
    right = {"items": [{"x": 1, "y": 2}], "outer": {"a": 1, "b": 2}}

    assert canonical_fingerprint(left) == canonical_fingerprint(right)


def test_utf8_is_emitted_directly_and_decoded_unicode_is_equivalent() -> None:
    direct = {"label": "café"}
    decoded = json.loads(r'{"label":"caf\u00e9"}')

    assert canonical_bytes(direct) == b'{"label":"caf\xc3\xa9"}'
    assert canonical_fingerprint(direct) == canonical_fingerprint(decoded)


def test_unicode_normalization_is_not_applied() -> None:
    composed = unicodedata.normalize("NFC", "e\u0301")
    decomposed = unicodedata.normalize("NFD", "é")

    assert composed != decomposed
    assert canonical_fingerprint({"value": composed}) != canonical_fingerprint(
        {"value": decomposed}
    )


def test_array_order_remains_significant() -> None:
    assert canonical_fingerprint({"items": [1, 2]}) != canonical_fingerprint({"items": [2, 1]})


def test_integer_and_float_representations_remain_distinct() -> None:
    assert canonical_bytes({"amount": 1}) == b'{"amount":1}'
    assert canonical_bytes({"amount": 1.0}) == b'{"amount":1.0}'
    assert canonical_fingerprint({"amount": 1}) != canonical_fingerprint({"amount": 1.0})


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_non_finite_numbers_are_rejected_at_any_depth(value: float) -> None:
    with pytest.raises(CanonicalizationError, match="finite"):
        canonical_bytes({"nested": [{"value": value}]})


def test_canonical_size_limit_is_inclusive_and_measured_as_utf8_bytes() -> None:
    empty_object_size = len(canonical_bytes({"v": ""}, max_bytes=None))
    below_limit = {"v": "x" * (MAX_CANONICAL_BYTES - empty_object_size - 1)}
    at_limit = {"v": "x" * (MAX_CANONICAL_BYTES - empty_object_size)}
    over_limit = {"v": "x" * (MAX_CANONICAL_BYTES - empty_object_size + 1)}

    assert len(canonical_bytes(below_limit)) == MAX_CANONICAL_BYTES - 1
    assert len(canonical_bytes(at_limit)) == MAX_CANONICAL_BYTES
    with pytest.raises(CanonicalPayloadTooLarge) as error:
        canonical_bytes(over_limit)

    assert error.value.actual_bytes == MAX_CANONICAL_BYTES + 1
    assert error.value.max_bytes == MAX_CANONICAL_BYTES


def test_multibyte_text_counts_encoded_bytes_not_characters() -> None:
    base_size = len(canonical_bytes({"v": ""}, max_bytes=None))
    remaining = MAX_CANONICAL_BYTES - base_size
    value = {"v": "é" * ((remaining // 2) + 1)}

    with pytest.raises(CanonicalPayloadTooLarge):
        canonical_bytes(value)


@pytest.mark.parametrize(
    "value",
    [
        {1: "integer key"},
        {"tuple": (1, 2)},
        {"bytes": b"not json"},
        {"set": {1, 2}},
    ],
)
def test_non_json_python_values_are_rejected(value: object) -> None:
    with pytest.raises(CanonicalizationError):
        canonical_bytes(value)


def test_circular_values_are_rejected_safely() -> None:
    circular: list[object] = []
    circular.append(circular)

    with pytest.raises(CanonicalizationError, match="Circular"):
        canonical_bytes(circular)


def test_fingerprint_wrapper_does_not_reduce_intent_size_allowance() -> None:
    empty_object_size = len(canonical_bytes({"v": ""}, max_bytes=None))
    intent = {"v": "x" * (MAX_CANONICAL_BYTES - empty_object_size)}

    fingerprint = intent_fingerprint("a" * 100, intent)

    assert fingerprint.startswith("sha256:")
    assert len(fingerprint) == len("sha256:") + 64


def test_resolution_fingerprint_includes_outcome_and_result() -> None:
    result = {"reason": "provider rejected before acceptance"}

    assert resolution_fingerprint("NOT_EXECUTED", result) == resolution_fingerprint(
        "NOT_EXECUTED", {"reason": "provider rejected before acceptance"}
    )
    assert resolution_fingerprint("NOT_EXECUTED", result) != resolution_fingerprint(
        "UNKNOWN", result
    )


def test_only_action_and_intent_are_fingerprint_inputs() -> None:
    intent = {"amount": 10, "currency": "USD"}
    baseline = intent_fingerprint("charge", intent)

    # Scope, key, owner, and lease are deliberately not arguments to the
    # fingerprint function and therefore cannot change its result.
    metadata_variants = [
        {"scope": "a", "key": "one", "owner": "first", "lease": 5},
        {"scope": "b", "key": "two", "owner": "second", "lease": 300},
    ]
    assert {intent_fingerprint("charge", intent) for _metadata in metadata_variants} == {baseline}
    assert intent_fingerprint("refund", intent) != baseline
    assert intent_fingerprint("charge", {"amount": 11, "currency": "USD"}) != baseline
