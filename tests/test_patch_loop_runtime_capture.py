from __future__ import annotations

import json
from copy import deepcopy

from patch_loop import RuntimeCaptureKind as ExportedRuntimeCaptureKind
from patch_loop import create_runtime_capture_event as exported_create_runtime_capture_event
from patch_loop.runtime_capture import (
    RuntimeCaptureEvent,
    RuntimeCaptureKind,
    create_runtime_capture_event,
    redact_runtime_capture_value,
    runtime_capture_json_schema,
    runtime_capture_to_patch_envelope,
)
from patch_loop.schema_v0 import PatchEnvelopeV0
from patch_loop.state_v0 import fold_state_v0

_TS = "2026-01-02T03:04:05Z"


def test_create_runtime_capture_event_is_deterministic_shadow_passive_and_exported() -> None:
    payload = {"model": "gpt-test", "messages": [{"role": "user", "content": "hello"}]}
    metadata = {"transport": "cli"}

    first = create_runtime_capture_event(
        RuntimeCaptureKind.MODEL_REQUEST,
        session_id="session-1",
        task_id="task-1",
        turn_id="turn-1",
        source="agent.loop",
        payload=payload,
        metadata=metadata,
        ts=_TS,
    )
    second = create_runtime_capture_event(
        "model_request",
        session_id="session-1",
        task_id="task-1",
        turn_id="turn-1",
        source="agent.loop",
        payload=deepcopy(payload),
        metadata=deepcopy(metadata),
        ts=_TS,
    )

    assert first == second
    assert first.capture_id == second.capture_id
    assert first.kind == RuntimeCaptureKind.MODEL_REQUEST
    assert first.ts == _TS
    assert first.metadata["shadow_only"] is True
    assert first.metadata["passive_capture"] is True
    assert first.metadata["no_live_execution"] is True
    assert first.metadata["no_state_mutation"] is True
    assert first.payload == payload
    assert ExportedRuntimeCaptureKind.MODEL_REQUEST == RuntimeCaptureKind.MODEL_REQUEST
    assert exported_create_runtime_capture_event("model_request", source="agent.loop", payload=payload, ts=_TS) == create_runtime_capture_event(
        "model_request", source="agent.loop", payload=payload, ts=_TS
    )


def test_patch_envelope_is_deterministic_shadow_passive_and_targets_runtime_capture_paths() -> None:
    event = create_runtime_capture_event(
        RuntimeCaptureKind.AGENT_TURN,
        capture_id="capture-fixed",
        session_id="session-1",
        task_id="task-1",
        turn_id="turn-1",
        source="agent.loop",
        payload={"phase": "complete"},
        ts=_TS,
    )

    patch_a = runtime_capture_to_patch_envelope(event, ts=_TS, actor_id="runtime-capture-test")
    patch_b = runtime_capture_to_patch_envelope(event, ts=_TS, actor_id="runtime-capture-test")

    assert isinstance(patch_a, PatchEnvelopeV0)
    assert patch_a.model_dump(mode="json") == patch_b.model_dump(mode="json")
    assert patch_a.id == "runtime-capture-capture-fixed"
    assert patch_a.session_id == "session-1"
    assert patch_a.actor_id == "runtime-capture-test"
    assert patch_a.actor_type == "system"
    assert patch_a.source == "patch_loop.runtime_capture"
    assert [op.path for op in patch_a.ops] == [
        "/runtime_captures/by_id/capture-fixed",
        "/runtime_captures/order/-",
    ]
    assert patch_a.ops[0].value["capture_id"] == "capture-fixed"
    assert patch_a.ops[1].value == "capture-fixed"
    assert patch_a.provenance["shadow_only"] is True
    assert patch_a.provenance["passive_capture"] is True
    assert patch_a.provenance["no_live_execution"] is True
    assert patch_a.provenance["no_state_mutation"] is True
    assert "runtime_capture_hash" in patch_a.provenance
    assert patch_a.visibility == "internal"
    assert patch_a.sensitivity == "low"


def test_payload_is_inert_data_and_command_like_content_is_never_executed(tmp_path) -> None:
    marker = tmp_path / "should-not-exist"
    event = create_runtime_capture_event(
        RuntimeCaptureKind.TOOL_CALL_REQUESTED,
        capture_id="tool-call-capture",
        source="tools.registry",
        payload={
            "tool_name": "terminal",
            "args": {"command": f"touch {marker}"},
            "callable": "subprocess.run",
        },
        ts=_TS,
    )

    patch = runtime_capture_to_patch_envelope(event, ts=_TS)

    assert marker.exists() is False
    assert patch.ops[0].value["payload"]["args"]["command"] == f"touch {marker}"
    assert patch.provenance["no_live_execution"] is True


def test_payload_and_metadata_inputs_are_not_mutated_and_are_redacted() -> None:
    payload = {
        "api_key": "synthetic-key",
        "nested": {"Authorization": "Bearer synthetic-token", "safe": "ok"},
        "messages": [{"role": "user", "content": "hello"}],
    }
    metadata = {"token": "synthetic-token", "trace": {"password": "synthetic-password", "safe": "ok"}}
    original_payload = deepcopy(payload)
    original_metadata = deepcopy(metadata)

    event = create_runtime_capture_event(
        RuntimeCaptureKind.MODEL_RESPONSE,
        source="agent.provider",
        payload=payload,
        metadata=metadata,
        ts=_TS,
    )

    assert payload == original_payload
    assert metadata == original_metadata
    assert event.payload["api_key"] == "[REDACTED]"
    assert event.payload["nested"]["Authorization"] == "[REDACTED]"
    assert event.payload["nested"]["safe"] == "ok"
    assert event.metadata["token"] == "[REDACTED]"
    assert event.metadata["trace"]["password"] == "[REDACTED]"
    assert event.metadata["trace"]["safe"] == "ok"
    assert redact_runtime_capture_value({"refresh_secret": "synthetic", "safe": ["x"]}) == {
        "refresh_secret": "[REDACTED]",
        "safe": ["x"],
    }
    assert redact_runtime_capture_value({"session_cookie": "synthetic-cookie", "Set-Cookie": "synthetic-cookie"}) == {
        "session_cookie": "[REDACTED]",
        "Set-Cookie": "[REDACTED]",
    }


def test_direct_model_and_dict_patch_conversion_enforce_redaction_and_safety_metadata() -> None:
    direct = RuntimeCaptureEvent(
        capture_id="direct-capture",
        kind=RuntimeCaptureKind.MODEL_REQUEST,
        source="agent.provider",
        payload={"api_key": "synthetic-direct"},
        metadata={"token": "synthetic-direct"},
        ts=_TS,
    )

    from_direct = runtime_capture_to_patch_envelope(direct, ts=_TS)
    from_dict = runtime_capture_to_patch_envelope(
        {
            "capture_id": "dict-capture",
            "kind": "tool_call_result",
            "source": "tools.registry",
            "payload": {"Authorization": "Bearer synthetic-dict"},
            "metadata": {"password": "synthetic-dict"},
            "ts": _TS,
        },
        ts=_TS,
    )

    assert direct.payload["api_key"] == "[REDACTED]"
    assert direct.metadata["token"] == "[REDACTED]"
    assert direct.metadata["shadow_only"] is True
    assert from_direct.ops[0].value["payload"]["api_key"] == "[REDACTED]"
    assert from_direct.ops[0].value["metadata"]["token"] == "[REDACTED]"
    assert from_dict.ops[0].value["payload"]["Authorization"] == "[REDACTED]"
    assert from_dict.ops[0].value["metadata"]["password"] == "[REDACTED]"
    assert from_dict.ops[0].value["metadata"]["no_state_mutation"] is True


def test_capture_id_rejects_json_pointer_metacharacters() -> None:
    for capture_id in ("bad/segment", "bad~segment"):
        try:
            create_runtime_capture_event(
                RuntimeCaptureKind.AGENT_TURN,
                capture_id=capture_id,
                source="agent.loop",
                payload={},
                ts=_TS,
            )
        except ValueError as exc:
            assert "capture_id" in str(exc)
        else:  # pragma: no cover - explicit failure path for readability
            raise AssertionError("capture_id with JSON pointer metacharacters should be rejected")


def test_runtime_capture_events_project_into_state_v0_without_raw_secret_values() -> None:
    event = create_runtime_capture_event(
        RuntimeCaptureKind.TOOL_CALL_RESULT,
        capture_id="tool-result-capture",
        session_id="session-3",
        source="tools.registry",
        payload={"result": {"exit_code": 0}, "token": "synthetic-token"},
        ts=_TS,
    )
    patch = runtime_capture_to_patch_envelope(event, ts=_TS)

    state = fold_state_v0([patch])
    dumped = json.dumps(state.model_dump(mode="json"), sort_keys=True)

    assert state.runtime_captures.order == ["tool-result-capture"]
    assert state.runtime_captures.by_id["tool-result-capture"].kind == RuntimeCaptureKind.TOOL_CALL_RESULT
    assert state.runtime_captures.by_id["tool-result-capture"].payload["token"] == "[REDACTED]"
    assert "synthetic-token" not in dumped


def test_runtime_capture_projection_ignores_order_entries_without_capture_payload() -> None:
    state = fold_state_v0(
        [
            {
                "id": "dangling-runtime-capture-order",
                "ts": _TS,
                "actor_id": "runtime-capture-test",
                "actor_type": "system",
                "source": "unit-test",
                "ops": [{"op": "add", "path": "/runtime_captures/order/-", "value": "missing-capture"}],
            }
        ]
    )

    assert state.runtime_captures.by_id == {}
    assert state.runtime_captures.order == []


def test_json_schema_and_serialization_round_trip() -> None:
    event = create_runtime_capture_event(
        RuntimeCaptureKind.ERROR,
        capture_id="error-capture",
        session_id="session-2",
        source="agent.loop",
        payload={"error_type": "ValueError", "message": "synthetic"},
        ts=_TS,
    )

    schema = runtime_capture_json_schema()
    round_tripped = RuntimeCaptureEvent.model_validate_json(event.model_dump_json())

    assert schema["title"] == "RuntimeCaptureEvent"
    assert "kind" in schema["properties"]
    assert round_tripped == event
    assert runtime_capture_to_patch_envelope(round_tripped, ts=_TS).ops[0].value["capture_id"] == "error-capture"


def test_runtime_capture_module_has_no_live_runtime_wiring() -> None:
    import patch_loop.runtime_capture as runtime_capture

    source = runtime_capture.__loader__.get_source(runtime_capture.__name__)  # type: ignore[union-attr]

    forbidden = ("subprocess", "requests", "socket", "PrimaryStateJournal", "default_patch_log_path", "service_restart")
    assert all(token not in source for token in forbidden)
