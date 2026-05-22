from __future__ import annotations

import dataclasses
import hashlib
import json
from collections.abc import Mapping, Sequence
from typing import Any


def _to_json_value(value: Any) -> Any:
    """Convert supported Python objects to JSON-compatible values deterministically."""

    if hasattr(value, "model_dump") and callable(value.model_dump):
        return _to_json_value(value.model_dump(mode="json"))

    if hasattr(value, "to_dict") and callable(value.to_dict):
        return _to_json_value(value.to_dict())

    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return _to_json_value(dataclasses.asdict(value))

    if isinstance(value, Mapping):
        return {str(key): _to_json_value(item) for key, item in value.items()}

    if isinstance(value, tuple):
        return [_to_json_value(item) for item in value]

    if isinstance(value, list):
        return [_to_json_value(item) for item in value]

    if isinstance(value, bytes):
        return value.decode("utf-8")

    if isinstance(value, Sequence) and not isinstance(value, str):
        return [_to_json_value(item) for item in value]

    return value


def canonical_json(value: Any) -> str:
    """Return deterministic compact JSON for hashes and replay comparisons.

    Pydantic models are dumped with ``mode="json"`` before serialization,
    legacy patch dataclasses use their public ``to_dict()`` representation, and
    dataclasses are converted without adding any runtime-derived values.
    """

    return json.dumps(
        _to_json_value(value),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def sha256_hex(text_or_bytes: str | bytes) -> str:
    """Return the SHA-256 hex digest for UTF-8 text or raw bytes."""

    data = text_or_bytes.encode("utf-8") if isinstance(text_or_bytes, str) else text_or_bytes
    return hashlib.sha256(data).hexdigest()


def state_hash(state: Any) -> str:
    """Return the SHA-256 hash of a canonical state representation."""

    return sha256_hex(canonical_json(state))


def patch_hash(patch_or_envelope_or_dict: Any) -> str:
    """Return the SHA-256 hash of a canonical patch/envelope representation."""

    return sha256_hex(canonical_json(patch_or_envelope_or_dict))
