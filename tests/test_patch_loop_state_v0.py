from __future__ import annotations

import pytest

from patch_loop import fold_state
from patch_loop.events import (
    assistant_message_patch,
    tool_call_patch,
    tool_result_patch,
    user_message_patch,
    verification_result_patch,
)
from patch_loop.schema import Patch
from patch_loop.schema_v0 import JsonPatchOp, PatchEnvelopeV0, upcast_patch_to_envelope_v0

pytest.importorskip("pydantic")

from patch_loop.state_v0 import (  # noqa: E402
    StateV0,
    default_state_v0,
    fold_state_v0,
    project_legacy_state_to_v0,
    state_v0_json_schema,
)


def _legacy_capture_patch_stream() -> list[Patch]:
    return [
        user_message_patch("sid", "hello", source="patch_loop.capture"),
        assistant_message_patch("sid", "hi", source="patch_loop.capture"),
        tool_call_patch("sid", "call-1", "terminal", {"command": "true"}, source="patch_loop.capture"),
        tool_result_patch("sid", "call-1", {"exit_code": 0}, source="patch_loop.capture"),
        verification_result_patch("sid", "targeted-tests", "passed", {"count": 4}, source="patch_loop.capture"),
    ]


def test_state_v0_has_expected_regions():
    state = default_state_v0()
    dumped = state.model_dump(mode="json")

    assert isinstance(state, StateV0)
    assert set(dumped) >= {
        "meta",
        "conversation_log",
        "tool_calls",
        "tool_results",
        "verifications",
        "pending_actions",
        "tool_registry",
        "artifacts",
        "goal",
        "errors",
        "foundry",
        "agent_registry",
        "metadata",
    }
    assert dumped["meta"]["state_schema_version"] == "0.1"
    assert dumped["tool_calls"] == {"by_id": {}, "order": []}
    assert dumped["tool_results"] == {"by_id": {}, "order": []}


def test_legacy_capture_projects_to_state_v0():
    patches = _legacy_capture_patch_stream()

    state = fold_state_v0(patches)

    assert state.conversation_log == [
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": "hi"},
    ]
    assert state.verifications == [
        {"name": "targeted-tests", "status": "passed", "details": {"count": 4}}
    ]
    assert state.meta.patch_count == len(patches)
    assert state.metadata["legacy_patch_count"] == len(patches)


def test_tool_calls_are_available_by_id_and_order():
    state = fold_state_v0(_legacy_capture_patch_stream())

    assert state.tool_calls.order == ["call-1"]
    call = state.tool_calls.by_id["call-1"]
    assert call.id == "call-1"
    assert call.call_id == "call-1"
    assert call.name == "terminal"
    assert call.arguments == {"command": "true"}
    assert call.session_id == "sid"
    assert call.source == "patch_loop.capture"


def test_tool_results_are_available_by_id_and_order():
    state = fold_state_v0(_legacy_capture_patch_stream())

    assert state.tool_results.order == ["call-1"]
    result = state.tool_results.by_id["call-1"]
    assert result.id == "call-1"
    assert result.call_id == "call-1"
    assert result.result == {"exit_code": 0}
    assert result.session_id == "sid"
    assert result.source == "patch_loop.capture"


def test_state_v0_json_schema_exports():
    schema = state_v0_json_schema()

    assert isinstance(schema, dict)
    assert schema["type"] == "object"
    assert "properties" in schema
    assert "tool_calls" in schema["properties"]
    assert "$defs" in schema or "definitions" in schema


def test_fold_state_v0_accepts_patch_envelopes_from_upcast():
    patches = _legacy_capture_patch_stream()
    envelopes = [upcast_patch_to_envelope_v0(patch) for patch in patches]

    from_patches = fold_state_v0(patches).model_dump(mode="json")
    from_envelopes = fold_state_v0(envelopes).model_dump(mode="json")

    assert from_envelopes == from_patches


def test_fold_state_v0_is_deterministic_for_same_patch_stream():
    patches = _legacy_capture_patch_stream()

    first = fold_state_v0(patches).model_dump(mode="json")
    second = fold_state_v0(patches).model_dump(mode="json")

    assert second == first


def test_multi_op_envelope_counts_as_one_patch_record():
    envelope = PatchEnvelopeV0(
        id="env-1",
        ts="2026-04-27T06:00:00Z",
        actor_id="system",
        actor_type="system",
        source="unit-test",
        ops=[
            {"op": "add", "path": "/conversation_log/-", "value": {"role": "user", "content": "hello"}},
            {"op": "add", "path": "/metadata/example", "value": {"ok": True}},
        ],
    )

    state = fold_state_v0([envelope])

    assert state.meta.patch_count == 1
    assert state.metadata["legacy_patch_count"] == 1
    assert state.metadata["example"] == {"ok": True}


def test_proposal_only_regions_do_not_project_from_direct_adds():
    records = [
        PatchEnvelopeV0(
            id="env-foundry",
            ts="2026-04-27T06:00:00Z",
            actor_id="system",
            actor_type="system",
            source="unit-test",
            ops=[JsonPatchOp(op="add", path="/foundry/intakes/raw", value={"unsafe": True})],
        ),
        PatchEnvelopeV0(
            id="env-hivemind",
            ts="2026-04-27T06:00:01Z",
            actor_id="system",
            actor_type="system",
            source="unit-test",
            ops=[JsonPatchOp(op="add", path="/hivemind/claims/raw", value={"unsafe": True})],
        ),
    ]

    state = fold_state_v0(records)

    assert state.foundry.intakes == {}
    assert state.hivemind.claims == {}
    assert state.hivemind.claim_order == []
    assert state.hivemind.canonical_facts == {}


def test_generated_ids_are_stable_when_legacy_tool_records_do_not_provide_ids():
    patches = [
        Patch(
            id="patch-without-call-id",
            ts="2026-04-27T06:00:00Z",
            session_id="sid",
            source="legacy-test",
            op="add",
            path="/tool_calls/-",
            value={"name": "terminal", "arguments": {"command": "true"}},
        )
    ]

    state = fold_state_v0(patches)

    assert state.tool_calls.order == ["legacy:patch-without-call-id:0"]
    assert state.tool_calls.by_id["legacy:patch-without-call-id:0"].name == "terminal"


def test_project_legacy_state_to_v0_preserves_legacy_folded_state():
    legacy = fold_state(_legacy_capture_patch_stream())

    state = project_legacy_state_to_v0(legacy)

    assert state.conversation_log == legacy["conversation_log"]
    assert state.tool_calls.order == ["call-1"]
    assert state.tool_results.order == ["call-1"]
    assert state.verifications == legacy["verifications"]


def test_legacy_fold_state_still_passes_existing_tests():
    legacy = fold_state(_legacy_capture_patch_stream())

    assert legacy["tool_calls"] == [
        {"call_id": "call-1", "name": "terminal", "arguments": {"command": "true"}}
    ]
    assert legacy["tool_results"] == [{"call_id": "call-1", "result": {"exit_code": 0}}]
    assert legacy["metadata"]["patch_count"] == 5
