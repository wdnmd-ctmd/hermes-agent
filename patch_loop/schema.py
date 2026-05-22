from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

PatchOp = str
VALID_PATCH_OPS = {"add", "replace", "remove"}


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


class PatchValidationError(ValueError):
    """Raised when a patch is malformed before state application."""


@dataclass(frozen=True)
class Patch:
    """Minimal JSON Patch-like operation captured by the shadow harness.

    The harness is observational: patches describe events/state transitions and
    can be replayed later, but creating or storing a patch does not alter agent
    behavior.
    """

    source: str
    op: PatchOp
    path: str
    value: Any = None
    id: str = field(default_factory=lambda: str(uuid4()))
    ts: str = field(default_factory=utc_now_iso)
    session_id: str | None = None
    provenance: dict[str, Any] | None = None
    confidence: float | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not self.id:
            raise PatchValidationError("id must be a non-empty string")
        if not isinstance(self.ts, str) or not self.ts:
            raise PatchValidationError("ts must be a non-empty string")
        if self.session_id is not None and not isinstance(self.session_id, str):
            raise PatchValidationError("session_id must be a string when provided")
        if not isinstance(self.op, str):
            raise PatchValidationError("op must be a string")
        if self.op not in VALID_PATCH_OPS:
            raise PatchValidationError(
                f"unsupported op {self.op!r}; expected one of {sorted(VALID_PATCH_OPS)}"
            )
        if not isinstance(self.source, str) or not self.source:
            raise PatchValidationError("source is required and must be a non-empty string")
        if not isinstance(self.path, str) or not self.path.startswith("/"):
            raise PatchValidationError("path must be an absolute JSON pointer like '/foo/bar'")
        if self.provenance is not None and not isinstance(self.provenance, dict):
            raise PatchValidationError("provenance must be an object when provided")
        if self.confidence is not None:
            if isinstance(self.confidence, bool) or not isinstance(self.confidence, int | float):
                raise PatchValidationError("confidence must be a number between 0 and 1")
            if not 0 <= self.confidence <= 1:
                raise PatchValidationError("confidence must be between 0 and 1")

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": self.id,
            "ts": self.ts,
            "source": self.source,
            "op": self.op,
            "path": self.path,
        }
        if self.session_id is not None:
            data["session_id"] = self.session_id
        if self.op in {"add", "replace"}:
            data["value"] = self.value
        if self.provenance is not None:
            data["provenance"] = self.provenance
        if self.confidence is not None:
            data["confidence"] = self.confidence
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Patch":
        if not isinstance(data, dict):
            raise PatchValidationError("patch record must be a JSON object")
        required = {"id", "ts", "source", "op", "path"}
        missing = sorted(required - set(data))
        if missing:
            raise PatchValidationError(f"patch record missing required fields: {missing}")
        return cls(
            id=data["id"],
            ts=data["ts"],
            session_id=data.get("session_id"),
            source=data["source"],
            op=data["op"],
            path=data["path"],
            value=data.get("value"),
            provenance=data.get("provenance"),
            confidence=data.get("confidence"),
        )
