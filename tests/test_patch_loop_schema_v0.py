from __future__ import annotations

import pytest

from patch_loop.schema import Patch


pytest.importorskip("pydantic")

from patch_loop.schema_v0 import (  # noqa: E402
    JsonPatchOp,
    PatchEnvelopeV0,
    PatchEnvelopeV0ValidationError,
    patch_envelope_v0_json_schema,
    upcast_patch_to_envelope_v0,
)


def test_legacy_patch_upcasts_to_envelope_v0_preserving_metadata_and_operation():
    patch = Patch(
        id="patch-1",
        ts="2026-04-27T06:00:00Z",
        source="patch_loop.capture",
        op="add",
        path="/conversation_log/-",
        value={"role": "user", "content": "hello"},
        session_id="session-1",
        provenance={"event": "user_message"},
        confidence=0.82,
    )

    envelope = upcast_patch_to_envelope_v0(patch)

    assert envelope.patch_schema_version == "0.1"
    assert envelope.state_schema_version == "0.1"
    assert envelope.id == patch.id
    assert envelope.ts == patch.ts
    assert envelope.session_id == patch.session_id
    assert envelope.source == patch.source
    assert envelope.actor_type == "system"
    assert envelope.actor_id == patch.source
    assert envelope.provenance == patch.provenance
    assert envelope.confidence == patch.confidence
    assert len(envelope.ops) == 1
    assert envelope.ops[0].model_dump(exclude_none=True) == {
        "op": "add",
        "path": "/conversation_log/-",
        "value": {"role": "user", "content": "hello"},
    }


def test_envelope_requires_non_empty_ops():
    with pytest.raises(PatchEnvelopeV0ValidationError, match="ops must contain at least one operation"):
        PatchEnvelopeV0(
            id="env-1",
            ts="2026-04-27T06:00:00Z",
            actor_id="system",
            actor_type="system",
            source="unit-test",
            ops=[],
        )


@pytest.mark.parametrize("op", ["add", "replace", "remove", "test"])
def test_envelope_supports_initial_json_patch_ops(op: str):
    operation = {"op": op, "path": "/metadata/example"}
    if op in {"add", "replace", "test"}:
        operation["value"] = {"ok": True}

    envelope = PatchEnvelopeV0(
        id=f"env-{op}",
        ts="2026-04-27T06:00:00Z",
        actor_id="verifier-1",
        actor_type="verifier",
        source="unit-test",
        ops=[operation],
    )

    assert envelope.ops[0].op == op
    assert envelope.ops[0].path == "/metadata/example"


def test_invalid_json_patch_op_is_rejected():
    with pytest.raises(PatchEnvelopeV0ValidationError, match="unsupported op"):
        JsonPatchOp(op="move", path="/metadata/example")


def test_json_schema_export_contains_schema_definitions():
    schema = patch_envelope_v0_json_schema()

    assert isinstance(schema, dict)
    assert schema["type"] == "object"
    assert "properties" in schema
    assert "ops" in schema["properties"]
    assert "$defs" in schema or "definitions" in schema


def test_existing_patch_api_still_works():
    patch = Patch(source="legacy", op="add", path="/metadata/example", value={"ok": True})

    assert patch.to_dict()["source"] == "legacy"
    assert Patch.from_dict(patch.to_dict()) == patch
