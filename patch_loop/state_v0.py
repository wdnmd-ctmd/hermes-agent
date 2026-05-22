from __future__ import annotations

from copy import deepcopy
from typing import Any, Iterable

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .foundry_intake import FOUNDRY_INTAKES_REGION, FoundryIntakeDraft
from .ontology import HIVEMIND_CLAIMS_REGION, OntologyClaim
from .runtime_capture import RuntimeCaptureEvent
from .schema import Patch
from .schema_v0 import PatchEnvelopeV0, upcast_patch_to_envelope_v0

STATE_SCHEMA_VERSION_V0 = "0.1"


class StateMetaV0(BaseModel):
    model_config = ConfigDict(extra="forbid")

    state_schema_version: str = STATE_SCHEMA_VERSION_V0
    patch_count: int = 0


class OrderedIdMapV0(BaseModel):
    model_config = ConfigDict(extra="forbid")

    by_id: dict[str, Any] = Field(default_factory=dict)
    order: list[str] = Field(default_factory=list)


class ToolCallRecordV0(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str
    call_id: str | None = None
    name: str | None = None
    arguments: dict[str, Any] = Field(default_factory=dict)
    session_id: str | None = None
    source: str | None = None
    patch_id: str | None = None
    ts: str | None = None


class ToolResultRecordV0(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str
    call_id: str | None = None
    result: Any = None
    session_id: str | None = None
    source: str | None = None
    patch_id: str | None = None
    ts: str | None = None


class ToolCallRegionV0(BaseModel):
    model_config = ConfigDict(extra="forbid")

    by_id: dict[str, ToolCallRecordV0] = Field(default_factory=dict)
    order: list[str] = Field(default_factory=list)


class ToolResultRegionV0(BaseModel):
    model_config = ConfigDict(extra="forbid")

    by_id: dict[str, ToolResultRecordV0] = Field(default_factory=dict)
    order: list[str] = Field(default_factory=list)


class GoalStateV0(BaseModel):
    model_config = ConfigDict(extra="allow")


class FoundryStateV0(BaseModel):
    model_config = ConfigDict(extra="allow")

    intakes: dict[str, Any] = Field(default_factory=dict)
    designs: dict[str, Any] = Field(default_factory=dict)
    artifact_bundles: dict[str, Any] = Field(default_factory=dict)
    security_reviews: dict[str, Any] = Field(default_factory=dict)
    eval_suites: dict[str, Any] = Field(default_factory=dict)
    approvals: dict[str, Any] = Field(default_factory=dict)
    install_plans: dict[str, Any] = Field(default_factory=dict)
    evolution_proposals: dict[str, Any] = Field(default_factory=dict)


class HiveMindStateV0(BaseModel):
    model_config = ConfigDict(extra="allow")

    claims: dict[str, Any] = Field(default_factory=dict)
    claim_order: list[str] = Field(default_factory=list)
    entities: dict[str, Any] = Field(default_factory=dict)
    relations: dict[str, Any] = Field(default_factory=dict)
    evidence: dict[str, Any] = Field(default_factory=dict)
    verifications: dict[str, Any] = Field(default_factory=dict)
    canonical_facts: dict[str, Any] = Field(default_factory=dict)


class AgentRegistryStateV0(BaseModel):
    model_config = ConfigDict(extra="allow")

    agents: dict[str, Any] = Field(default_factory=dict)
    indexes: dict[str, Any] = Field(default_factory=dict)
    lifecycle_events: list[dict[str, Any]] = Field(default_factory=list)


class RuntimeCaptureRegionV0(BaseModel):
    model_config = ConfigDict(extra="forbid")

    by_id: dict[str, RuntimeCaptureEvent] = Field(default_factory=dict)
    order: list[str] = Field(default_factory=list)


class StateV0(BaseModel):
    """Typed ASK/SOAT state projection v0.1.

    This projection is intentionally inert: folding patches into StateV0 only
    reconstructs state from caller-supplied records. It does not dispatch tools,
    write the default patch log, activate runtime behavior, or promote facts.
    """

    model_config = ConfigDict(extra="forbid")

    meta: StateMetaV0 = Field(default_factory=StateMetaV0)
    conversation_log: list[dict[str, Any]] = Field(default_factory=list)
    tool_calls: ToolCallRegionV0 = Field(default_factory=ToolCallRegionV0)
    tool_results: ToolResultRegionV0 = Field(default_factory=ToolResultRegionV0)
    verifications: list[dict[str, Any]] = Field(default_factory=list)
    pending_actions: OrderedIdMapV0 = Field(default_factory=OrderedIdMapV0)
    tool_registry: dict[str, Any] = Field(default_factory=dict)
    artifacts: OrderedIdMapV0 = Field(default_factory=OrderedIdMapV0)
    goal: GoalStateV0 = Field(default_factory=GoalStateV0)
    errors: list[dict[str, Any]] = Field(default_factory=list)
    foundry: FoundryStateV0 = Field(default_factory=FoundryStateV0)
    hivemind: HiveMindStateV0 = Field(default_factory=HiveMindStateV0)
    agent_registry: AgentRegistryStateV0 = Field(default_factory=AgentRegistryStateV0)
    runtime_captures: RuntimeCaptureRegionV0 = Field(default_factory=RuntimeCaptureRegionV0)
    metadata: dict[str, Any] = Field(default_factory=dict)


def default_state_v0() -> StateV0:
    """Return an empty typed ASK/SOAT state projection."""

    return StateV0(metadata={"legacy_patch_count": 0})


def _stable_record_id(value: Any, patch_id: str | None, op_index: int, *candidate_keys: str) -> str:
    if isinstance(value, dict):
        for key in candidate_keys:
            candidate = value.get(key)
            if isinstance(candidate, str) and candidate:
                return candidate
    if patch_id:
        return f"legacy:{patch_id}:{op_index}"
    return f"legacy:missing-patch-id:{op_index}"


def _append_ordered(region: Any, record_id: str, record: Any) -> None:
    region.by_id[record_id] = record
    if record_id not in region.order:
        region.order.append(record_id)


def _unique_record_id(region: Any, preferred_id: str) -> str:
    if preferred_id not in region.by_id:
        return preferred_id
    suffix = 2
    while f"{preferred_id}~{suffix}" in region.by_id:
        suffix += 1
    return f"{preferred_id}~{suffix}"


def _tool_call_record_data(
    value: Any,
    record_id: str,
    *,
    session_id: str | None = None,
    source: str | None = None,
    patch_id: str | None = None,
    ts: str | None = None,
) -> dict[str, Any]:
    value_dict = deepcopy(value) if isinstance(value, dict) else {"value": deepcopy(value)}
    value_dict.update(
        {
            "id": record_id,
            "call_id": value.get("call_id") if isinstance(value, dict) and isinstance(value.get("call_id"), str) else None,
            "name": value.get("name") if isinstance(value, dict) and isinstance(value.get("name"), str) else None,
            "arguments": value.get("arguments") if isinstance(value, dict) and isinstance(value.get("arguments"), dict) else {},
            "session_id": session_id,
            "source": source,
            "patch_id": patch_id,
            "ts": ts,
        }
    )
    return value_dict


def _tool_result_record_data(
    value: Any,
    record_id: str,
    *,
    session_id: str | None = None,
    source: str | None = None,
    patch_id: str | None = None,
    ts: str | None = None,
) -> dict[str, Any]:
    value_dict = deepcopy(value) if isinstance(value, dict) else {"result": deepcopy(value)}
    value_dict.update(
        {
            "id": record_id,
            "call_id": value.get("call_id") if isinstance(value, dict) and isinstance(value.get("call_id"), str) else None,
            "result": value.get("result") if isinstance(value, dict) else deepcopy(value),
            "session_id": session_id,
            "source": source,
            "patch_id": patch_id,
            "ts": ts,
        }
    )
    return value_dict


def _as_envelope(record: Patch | PatchEnvelopeV0 | dict[str, Any]) -> PatchEnvelopeV0:
    if isinstance(record, PatchEnvelopeV0):
        return PatchEnvelopeV0.model_validate(record.model_dump(mode="json"))
    if isinstance(record, Patch):
        return upcast_patch_to_envelope_v0(record)
    if isinstance(record, dict):
        if "ops" in record:
            return PatchEnvelopeV0.model_validate(record)
        return upcast_patch_to_envelope_v0(Patch.from_dict(record))
    raise TypeError(f"expected Patch or PatchEnvelopeV0, got {type(record).__name__}")


def _project_foundry_intake(state: StateV0, path: str, value: Any) -> None:
    child = path.removeprefix(f"{FOUNDRY_INTAKES_REGION}/")
    if not child or "/" in child or "\\" in child or "." in child or "~" in child:
        return
    try:
        draft = FoundryIntakeDraft.model_validate(value).model_dump(mode="json")
    except (TypeError, ValueError, ValidationError):
        return
    if draft.get("intake_id") != child:
        return
    state.foundry.intakes[child] = deepcopy(draft)


def _validated_hivemind_claim_projection(path: str, value: Any) -> tuple[str, dict[str, Any]] | None:
    claim_id = path.removeprefix(f"{HIVEMIND_CLAIMS_REGION}/")
    if not claim_id or "/" in claim_id:
        return None
    try:
        normalized_path = OntologyClaim.model_validate(
            {
                "claim_id": claim_id,
                "subject_entity_id": "path-validation-subject",
                "predicate": "path_validation",
                "object_value": "path validation",
                "statement": "path validation",
                "evidence_refs": ["path-validation-evidence"],
                "provenance": "path validation",
                "asserted_by": "path validation",
                "created_ts": "1970-01-01T00:00:00Z",
                "status": "proposed",
            }
        ).claim_id
        claim = OntologyClaim.model_validate(value)
    except (TypeError, ValueError, ValidationError):
        return None
    if claim_id != normalized_path or claim_id != claim.claim_id:
        return None
    return claim_id, claim.model_dump(mode="json")


def _project_runtime_capture_by_id(state: StateV0, path: str, value: Any) -> None:
    capture_id = path.removeprefix("/runtime_captures/by_id/")
    if not capture_id or "/" in capture_id or "~" in capture_id:
        return
    try:
        event = RuntimeCaptureEvent.model_validate(value)
    except (TypeError, ValueError, ValidationError):
        return
    if event.capture_id != capture_id:
        return
    state.runtime_captures.by_id[capture_id] = event


def _project_runtime_capture_order(state: StateV0, value: Any) -> None:
    if not isinstance(value, str) or not value or "/" in value or "~" in value:
        return
    if value not in state.runtime_captures.by_id:
        return
    if value not in state.runtime_captures.order:
        state.runtime_captures.order.append(value)


def _apply_add(state: StateV0, envelope: PatchEnvelopeV0, path: str, value: Any, op_index: int) -> None:
    if path == "/conversation_log/-":
        state.conversation_log.append(deepcopy(value))
        return

    if path == "/tool_calls/-":
        record_id = _unique_record_id(
            state.tool_calls,
            _stable_record_id(value, envelope.id, op_index, "id", "call_id"),
        )
        record = ToolCallRecordV0(
            **_tool_call_record_data(
                value,
                record_id,
                session_id=envelope.session_id,
                source=envelope.source,
                patch_id=envelope.id,
                ts=envelope.ts,
            )
        )
        _append_ordered(state.tool_calls, record_id, record)
        return

    if path == "/tool_results/-":
        record_id = _unique_record_id(
            state.tool_results,
            _stable_record_id(value, envelope.id, op_index, "id", "result_id", "call_id"),
        )
        record = ToolResultRecordV0(
            **_tool_result_record_data(
                value,
                record_id,
                session_id=envelope.session_id,
                source=envelope.source,
                patch_id=envelope.id,
                ts=envelope.ts,
            )
        )
        _append_ordered(state.tool_results, record_id, record)
        return

    if path == "/verifications/-":
        state.verifications.append(deepcopy(value))
        return

    if path == "/errors/-":
        state.errors.append(deepcopy(value))
        return

    if path.startswith(f"{FOUNDRY_INTAKES_REGION}/"):
        _project_foundry_intake(state, path, value)
        return

    if path.startswith(f"{HIVEMIND_CLAIMS_REGION}/"):
        projected = _validated_hivemind_claim_projection(path, value)
        if projected is not None:
            claim_id, claim_json = projected
            state.hivemind.claims[claim_id] = claim_json
            if claim_id not in state.hivemind.claim_order:
                state.hivemind.claim_order.append(claim_id)
        return

    if path.startswith("/runtime_captures/by_id/"):
        _project_runtime_capture_by_id(state, path, value)
        return

    if path == "/runtime_captures/order/-":
        _project_runtime_capture_order(state, value)
        return

    if path.startswith("/metadata/"):
        key = path.removeprefix("/metadata/")
        if key and "/" not in key:
            state.metadata[key] = deepcopy(value)
        return


def _apply_replace(state: StateV0, path: str, value: Any) -> None:
    if path == "/metadata":
        state.metadata = deepcopy(value) if isinstance(value, dict) else {"value": deepcopy(value)}
        return
    if path.startswith("/metadata/"):
        key = path.removeprefix("/metadata/")
        if key and "/" not in key:
            state.metadata[key] = deepcopy(value)
        return


def _apply_remove(state: StateV0, path: str) -> None:
    if path.startswith("/metadata/"):
        key = path.removeprefix("/metadata/")
        if key and "/" not in key:
            state.metadata.pop(key, None)


def _apply_envelope(state: StateV0, envelope: PatchEnvelopeV0) -> None:
    for op_index, op in enumerate(envelope.ops):
        if op.op == "add":
            _apply_add(state, envelope, op.path, op.value, op_index)
        elif op.op == "replace":
            _apply_replace(state, op.path, op.value)
        elif op.op == "remove":
            _apply_remove(state, op.path)
        elif op.op == "test":
            continue
    state.meta.patch_count += 1
    state.metadata["legacy_patch_count"] = state.meta.patch_count


def fold_state_v0(
    patches_or_envelopes: Iterable[Patch | PatchEnvelopeV0 | dict[str, Any]],
    initial_state: StateV0 | dict[str, Any] | None = None,
) -> StateV0:
    """Fold legacy patches or PatchEnvelopeV0 records into typed StateV0."""

    if initial_state is None:
        state = default_state_v0()
    elif isinstance(initial_state, StateV0):
        state = StateV0.model_validate(initial_state.model_dump(mode="python"))
    else:
        state = StateV0.model_validate(deepcopy(initial_state))

    for record in patches_or_envelopes:
        _apply_envelope(state, _as_envelope(record))
    return StateV0.model_validate(state.model_dump(mode="python"))


def project_legacy_state_to_v0(legacy_state: dict[str, Any]) -> StateV0:
    """Project an already-folded legacy HarnessState/dict into StateV0."""

    state = default_state_v0()
    state.conversation_log = deepcopy(legacy_state.get("conversation_log", []))
    for index, value in enumerate(legacy_state.get("tool_calls", [])):
        record_id = _stable_record_id(value, None, index, "id", "call_id")
        record = ToolCallRecordV0(**_tool_call_record_data(value, record_id))
        _append_ordered(state.tool_calls, record_id, record)
    for index, value in enumerate(legacy_state.get("tool_results", [])):
        record_id = _stable_record_id(value, None, index, "id", "result_id", "call_id")
        record = ToolResultRecordV0(**_tool_result_record_data(value, record_id))
        _append_ordered(state.tool_results, record_id, record)
    state.verifications = deepcopy(legacy_state.get("verifications", []))
    metadata = deepcopy(legacy_state.get("metadata", {}))
    patch_count = int(metadata.get("patch_count", 0)) if isinstance(metadata, dict) else 0
    state.meta.patch_count = patch_count
    state.metadata = metadata if isinstance(metadata, dict) else {}
    state.metadata["legacy_patch_count"] = patch_count
    return StateV0.model_validate(state.model_dump(mode="python"))


def state_v0_json_schema() -> dict[str, Any]:
    """Return JSON Schema for StateV0."""

    return StateV0.model_json_schema()
