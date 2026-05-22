from __future__ import annotations

from copy import deepcopy
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .canonical import canonical_json, state_hash
from .schema_v0 import JsonPatchOp, PatchEnvelopeV0

_DEFAULT_TS = "1970-01-01T00:00:00Z"
_DEFAULT_ACTOR_ID = "ask-runtime-capture"
_REDACTED = "[REDACTED]"
_SECRET_KEY_PARTS = (
    "api_key",
    "apikey",
    "authorization",
    "auth_token",
    "access_token",
    "refresh_token",
    "token",
    "password",
    "passwd",
    "secret",
    "credential",
    "private_key",
    "cookie",
)


class RuntimeCaptureKind(StrEnum):
    AGENT_TURN = "agent_turn"
    MODEL_REQUEST = "model_request"
    MODEL_RESPONSE = "model_response"
    TOOL_CALL_REQUESTED = "tool_call_requested"
    TOOL_CALL_RESULT = "tool_call_result"
    ERROR = "error"
    SESSION_CHECKPOINT = "session_checkpoint"


class _RuntimeCaptureModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RuntimeCaptureEvent(_RuntimeCaptureModel):
    """Passive, shadow-only representation of an observed runtime signal.

    RuntimeCaptureEvent is data only. It records that Hermes observed a runtime
    signal, but constructing, serializing, or converting it to a PatchEnvelopeV0
    never dispatches tools, executes command-like payloads, or mutates live
    runtime state.
    """

    capture_id: str
    kind: RuntimeCaptureKind
    session_id: str | None = None
    task_id: str | None = None
    turn_id: str | None = None
    source: str
    payload: dict[str, Any] = Field(default_factory=dict)
    ts: str = _DEFAULT_TS
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("capture_id")
    @classmethod
    def _capture_id_safe(cls, value: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("capture_id must be a non-empty string")
        value = value.strip()
        if any(ch in value for ch in ("/", "~")):
            raise ValueError("capture_id must not contain JSON pointer metacharacters")
        return value

    @field_validator("source", "ts")
    @classmethod
    def _non_empty_string(cls, value: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("must be a non-empty string")
        return value.strip()

    @field_validator("session_id", "task_id", "turn_id")
    @classmethod
    def _optional_non_empty_string(cls, value: str | None) -> str | None:
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise ValueError("must be a non-empty string when provided")
        return value.strip() if isinstance(value, str) else value

    @model_validator(mode="after")
    def _enforce_inert_redacted_payloads(self) -> "RuntimeCaptureEvent":
        self.payload = redact_runtime_capture_value(deepcopy(self.payload))
        self.metadata = _safety_metadata(redact_runtime_capture_value(deepcopy(self.metadata)))
        return self


def create_runtime_capture_event(
    kind: RuntimeCaptureKind | str,
    *,
    capture_id: str | None = None,
    session_id: str | None = None,
    task_id: str | None = None,
    turn_id: str | None = None,
    source: str,
    payload: dict[str, Any] | None = None,
    ts: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> RuntimeCaptureEvent:
    """Create a deterministic passive runtime-capture event.

    Caller-provided payload and metadata are deep-copied and redacted before
    being embedded, so live structures are not mutated and obvious credentials
    are not preserved in shadow artifacts.
    """

    normalized_kind = RuntimeCaptureKind(kind)
    timestamp = ts or _DEFAULT_TS
    copied_payload = redact_runtime_capture_value(deepcopy(payload or {}))
    copied_metadata = _safety_metadata(redact_runtime_capture_value(deepcopy(metadata or {})))
    if capture_id is None:
        capture_id = _runtime_capture_id(
            normalized_kind,
            session_id,
            task_id,
            turn_id,
            source,
            copied_payload,
            timestamp,
            copied_metadata,
        )
    return RuntimeCaptureEvent(
        capture_id=capture_id,
        kind=normalized_kind,
        session_id=session_id,
        task_id=task_id,
        turn_id=turn_id,
        source=source,
        payload=copied_payload,
        ts=timestamp,
        metadata=copied_metadata,
    )


def runtime_capture_to_patch_envelope(
    event: RuntimeCaptureEvent | dict[str, Any],
    *,
    ts: str | None = None,
    actor_id: str | None = None,
) -> PatchEnvelopeV0:
    normalized = RuntimeCaptureEvent.model_validate(
        event.model_dump(mode="json") if isinstance(event, RuntimeCaptureEvent) else deepcopy(event)
    )
    event_json = normalized.model_dump(mode="json")
    event_hash = runtime_capture_hash(normalized)
    return PatchEnvelopeV0(
        id=f"runtime-capture-{normalized.capture_id}",
        ts=ts or normalized.ts or _DEFAULT_TS,
        session_id=normalized.session_id,
        actor_id=actor_id or _DEFAULT_ACTOR_ID,
        actor_type="system",
        source="patch_loop.runtime_capture",
        causation_id=normalized.turn_id,
        correlation_id=normalized.task_id,
        ops=[
            JsonPatchOp(op="add", path=f"/runtime_captures/by_id/{normalized.capture_id}", value=event_json),
            JsonPatchOp(op="add", path="/runtime_captures/order/-", value=normalized.capture_id),
        ],
        provenance={
            "shadow_only": True,
            "passive_capture": True,
            "no_live_execution": True,
            "no_state_mutation": True,
            "runtime_capture_hash": event_hash,
            "canonical_json": canonical_json(event_json),
        },
        visibility="internal",
        sensitivity="low",
        confidence=1.0,
    )


def runtime_capture_hash(event_or_payload: RuntimeCaptureEvent | dict[str, Any]) -> str:
    event = RuntimeCaptureEvent.model_validate(
        event_or_payload.model_dump(mode="json") if isinstance(event_or_payload, RuntimeCaptureEvent) else deepcopy(event_or_payload)
    )
    return state_hash(event.model_dump(mode="json"))


def runtime_capture_json_schema() -> dict[str, Any]:
    return RuntimeCaptureEvent.model_json_schema()


def redact_runtime_capture_value(value: Any) -> Any:
    """Redact obvious credential-bearing fields from capture payloads.

    Redaction is key-driven so ordinary runtime text is preserved while common
    credential field names are replaced before entering shadow artifacts.
    """

    if isinstance(value, dict):
        redacted: dict[str, Any] = {}
        for key, item in value.items():
            key_text = str(key)
            if _is_secret_key(key_text):
                redacted[key_text] = _REDACTED
            else:
                redacted[key_text] = redact_runtime_capture_value(item)
        return redacted
    if isinstance(value, list):
        return [redact_runtime_capture_value(item) for item in value]
    if isinstance(value, tuple):
        return [redact_runtime_capture_value(item) for item in value]
    return value


def _safety_metadata(metadata: dict[str, Any]) -> dict[str, Any]:
    safe = dict(metadata)
    safe.update(
        {
            "shadow_only": True,
            "passive_capture": True,
            "no_live_execution": True,
            "no_state_mutation": True,
        }
    )
    return safe


def _is_secret_key(key: str) -> bool:
    normalized = key.lower().replace("-", "_").replace(" ", "_")
    return any(part in normalized for part in _SECRET_KEY_PARTS)


def _runtime_capture_id(
    kind: RuntimeCaptureKind,
    session_id: str | None,
    task_id: str | None,
    turn_id: str | None,
    source: str,
    payload: dict[str, Any],
    ts: str,
    metadata: dict[str, Any],
) -> str:
    seed = {
        "kind": kind,
        "session_id": session_id,
        "task_id": task_id,
        "turn_id": turn_id,
        "source": source,
        "payload": payload,
        "ts": ts,
        "metadata": metadata,
    }
    return f"rc-{state_hash(seed)[:24]}"


__all__ = [
    "RuntimeCaptureEvent",
    "RuntimeCaptureKind",
    "create_runtime_capture_event",
    "redact_runtime_capture_value",
    "runtime_capture_hash",
    "runtime_capture_json_schema",
    "runtime_capture_to_patch_envelope",
]
