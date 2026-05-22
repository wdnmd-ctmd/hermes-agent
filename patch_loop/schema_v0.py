from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .schema import Patch

PatchSchemaVersionV0 = Literal["0.1"]
StateSchemaVersionV0 = str
JsonPatchOpNameV0 = Literal["add", "replace", "remove", "test"]
ActorTypeV0 = Literal["user", "assistant", "tool", "verifier", "system", "subagent", "foundry"]
VisibilityV0 = Literal["private", "internal", "exportable"]
SensitivityV0 = Literal["none", "low", "medium", "high", "secret"]

# Pydantic v2 validation errors are ValueError subclasses. Exporting this name
# keeps callers insulated from pydantic internals while still allowing them to
# catch schema construction failures.
PatchEnvelopeV0ValidationError = ValueError

VALID_JSON_PATCH_OPS_V0 = {"add", "replace", "remove", "test"}


class JsonPatchOp(BaseModel):
    """Forward-compatible RFC 6902 operation subset for PatchEnvelopeV0."""

    model_config = ConfigDict(extra="forbid")

    op: JsonPatchOpNameV0
    path: str
    value: Any = None

    @field_validator("op", mode="before")
    @classmethod
    def _validate_supported_op(cls, value: Any) -> Any:
        if not isinstance(value, str):
            raise ValueError("op must be a string")
        if value not in VALID_JSON_PATCH_OPS_V0:
            raise ValueError(
                f"unsupported op {value!r}; expected one of {sorted(VALID_JSON_PATCH_OPS_V0)}"
            )
        return value

    @field_validator("path")
    @classmethod
    def _validate_path(cls, value: str) -> str:
        if not isinstance(value, str) or not value.startswith("/"):
            raise ValueError("path must be an absolute JSON pointer like '/foo/bar'")
        return value


class Precondition(BaseModel):
    """Placeholder extension point for future verifier preconditions."""

    model_config = ConfigDict(extra="allow")


class Claim(BaseModel):
    """Placeholder extension point for future proof-carrying patch claims."""

    model_config = ConfigDict(extra="allow")


class ExpectedEffect(BaseModel):
    """Placeholder extension point for future expected-effect verification."""

    model_config = ConfigDict(extra="allow")


class ForbiddenEffect(BaseModel):
    """Placeholder extension point for future forbidden-effect verification."""

    model_config = ConfigDict(extra="allow")


class ProofBundle(BaseModel):
    """Placeholder extension point for future verifier evidence bundles."""

    model_config = ConfigDict(extra="allow")


class PatchEnvelopeV0(BaseModel):
    """SOAT Patch Envelope v0.1.

    This schema is additive and forward-compatible. It does not replace the
    legacy single-operation ``patch_loop.schema.Patch`` used by the current
    shadow harness; use ``upcast_patch_to_envelope_v0`` for read-time
    compatibility with existing JSONL records.
    """

    model_config = ConfigDict(extra="forbid")

    patch_schema_version: PatchSchemaVersionV0 = "0.1"
    state_schema_version: StateSchemaVersionV0 = "0.1"
    id: str
    ts: str
    session_id: str | None = None
    run_id: str | None = None
    actor_id: str
    actor_type: ActorTypeV0
    source: str
    parents: list[str] = Field(default_factory=list)
    causation_id: str | None = None
    correlation_id: str | None = None
    ops: list[JsonPatchOp]
    preconditions: list[Precondition] = Field(default_factory=list)
    claims: list[Claim] = Field(default_factory=list)
    expected_effects: list[ExpectedEffect] = Field(default_factory=list)
    forbidden_effects: list[ForbiddenEffect] = Field(default_factory=list)
    proof: ProofBundle | None = None
    provenance: dict[str, Any] = Field(default_factory=dict)
    visibility: VisibilityV0 = "internal"
    sensitivity: SensitivityV0 = "low"
    confidence: float | None = None

    @field_validator("id", "ts", "actor_id", "source")
    @classmethod
    def _validate_non_empty_string(cls, value: str) -> str:
        if not isinstance(value, str) or not value:
            raise ValueError("must be a non-empty string")
        return value

    @field_validator("session_id", "run_id", "causation_id", "correlation_id")
    @classmethod
    def _validate_optional_string(cls, value: str | None) -> str | None:
        if value is not None and not isinstance(value, str):
            raise ValueError("must be a string when provided")
        return value

    @field_validator("ops")
    @classmethod
    def _validate_non_empty_ops(cls, value: list[JsonPatchOp]) -> list[JsonPatchOp]:
        if not value:
            raise ValueError("ops must contain at least one operation")
        return value

    @field_validator("confidence")
    @classmethod
    def _validate_confidence(cls, value: float | None) -> float | None:
        if value is None:
            return value
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise ValueError("confidence must be a number between 0 and 1")
        if not 0 <= value <= 1:
            raise ValueError("confidence must be between 0 and 1")
        return float(value)


def upcast_patch_to_envelope_v0(patch: Patch) -> PatchEnvelopeV0:
    """Read-time upcaster from legacy single-op Patch to PatchEnvelopeV0."""

    return PatchEnvelopeV0(
        id=patch.id,
        ts=patch.ts,
        session_id=patch.session_id,
        actor_id=patch.source,
        actor_type="system",
        source=patch.source,
        ops=[JsonPatchOp(op=patch.op, path=patch.path, value=patch.value)],
        provenance=patch.provenance or {},
        confidence=patch.confidence,
    )


def patch_envelope_v0_json_schema() -> dict[str, Any]:
    """Return the JSON Schema representation for PatchEnvelopeV0."""

    return PatchEnvelopeV0.model_json_schema()
