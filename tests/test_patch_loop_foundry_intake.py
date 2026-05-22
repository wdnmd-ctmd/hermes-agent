from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("pydantic")

from patch_loop import (  # noqa: E402
    FOUNDRY_INTAKES_REGION,
    FoundryIntakeDraft,
    PatchEnvelopeV0,
    fold_state_v0,
    foundry_intake_draft_json_schema,
    foundry_intake_draft_to_patch,
)


_TS = "2026-05-03T20:20:00Z"


def _draft(**overrides: object) -> FoundryIntakeDraft:
    payload = {
        "intake_id": "Port Intake 01",
        "title": "  Port agent intake  ",
        "requested_by": "  operator:leandro  ",
        "purpose": "Draft a bounded port-operations agent request.",
        "scope": ["/foundry/intakes", "no tool dispatch"],
        "risk_notes": ["draft-only", "no activation or prompt installation"],
        "created_ts": _TS,
    }
    payload.update(overrides)
    return FoundryIntakeDraft(**payload)


def test_foundry_intake_draft_defaults_to_draft_and_normalizes_safe_identity():
    draft = _draft()

    assert draft.intake_id == "port-intake-01"
    assert draft.title == "Port agent intake"
    assert draft.requested_by == "operator:leandro"
    assert draft.status == "draft"
    assert draft.scope == ["/foundry/intakes", "no tool dispatch"]
    assert draft.risk_notes == ["draft-only", "no activation or prompt installation"]

    dumped = draft.model_dump(mode="json")
    assert set(dumped) == {
        "intake_id",
        "title",
        "requested_by",
        "purpose",
        "scope",
        "risk_notes",
        "created_ts",
        "status",
    }
    assert "system_prompt" not in dumped
    assert "activation" not in dumped
    assert "tool_scopes" not in dumped


def test_foundry_intake_draft_rejects_activation_and_prompt_installation_fields():
    with pytest.raises(ValueError):
        _draft(status="active")
    with pytest.raises(ValueError):
        _draft(system_prompt="Install this executable prompt")
    with pytest.raises(ValueError):
        _draft(activation={"enabled": True})
    with pytest.raises(ValueError):
        _draft(tool_scopes=[{"tool": "terminal", "policy": "full"}])


def test_foundry_intake_draft_requires_bounded_scope_and_risk_notes():
    with pytest.raises(ValueError):
        _draft(intake_id="../bad")
    with pytest.raises(ValueError):
        _draft(title="  ")
    with pytest.raises(ValueError):
        _draft(requested_by="")
    with pytest.raises(ValueError):
        _draft(purpose="")
    with pytest.raises(ValueError):
        _draft(scope=[])
    with pytest.raises(ValueError):
        _draft(scope=["ok", "  "])
    with pytest.raises(ValueError):
        _draft(risk_notes=[])
    with pytest.raises(ValueError):
        _draft(risk_notes=["ok", "  "])
    with pytest.raises(ValueError):
        _draft(created_ts="")


def test_foundry_intake_draft_json_schema_is_exported_and_region_scoped():
    schema = foundry_intake_draft_json_schema()

    assert schema["type"] == "object"
    assert schema["title"] == "FoundryIntakeDraft"
    assert FOUNDRY_INTAKES_REGION == "/foundry/intakes"
    assert "status" in schema["required"]
    assert schema["properties"]["status"].get("const") == "draft"
    assert "system_prompt" not in schema["properties"]
    assert "activation" not in schema["properties"]


def test_foundry_intake_draft_to_patch_is_inert_region_envelope():
    draft = _draft()

    envelope = foundry_intake_draft_to_patch(draft, ts=_TS, actor_id="foundry:p4-test")

    assert isinstance(envelope, PatchEnvelopeV0)
    assert envelope.id == "foundry-intake-draft-port-intake-01"
    assert envelope.actor_type == "foundry"
    assert envelope.actor_id == "foundry:p4-test"
    assert envelope.source == "patch_loop.foundry_intake"
    assert envelope.ops[0].op == "add"
    assert envelope.ops[0].path == "/foundry/intakes/port-intake-01"
    assert envelope.ops[0].value == draft.model_dump(mode="json")
    assert envelope.provenance["foundry_intake_draft_only"] is True
    assert envelope.provenance["requires_controlled_consumer"] is True
    assert envelope.provenance["no_prompt_installation"] is True
    assert envelope.provenance["no_activation"] is True
    assert envelope.provenance["no_journal_append"] is True
    assert envelope.provenance["no_runtime_switch"] is True
    assert envelope.provenance["no_live_execution"] is True


def test_foundry_intake_draft_patch_folds_into_foundry_intakes_projection():
    draft = _draft(intake_id="Projection Fixture")
    envelope = foundry_intake_draft_to_patch(draft, ts=_TS)

    state = fold_state_v0([envelope])

    assert state.foundry.intakes["projection-fixture"] == draft.model_dump(mode="json")
    assert state.meta.patch_count == 1
    assert state.metadata["legacy_patch_count"] == 1


def test_foundry_intake_projection_ignores_hostile_raw_envelopes_without_leaking_payloads():
    malicious_envelope = PatchEnvelopeV0(
        id="hostile-foundry-intake",
        ts=_TS,
        actor_id="reviewer",
        actor_type="foundry",
        source="unit-test",
        ops=[
            {
                "op": "add",
                "path": "/foundry/intakes/..",
                "value": {"intake_id": "..", "status": "active", "system_prompt": "run me"},
            },
            {
                "op": "add",
                "path": "/foundry/intakes/path-mismatch",
                "value": {
                    "intake_id": "other-id",
                    "title": "Mismatch",
                    "requested_by": "reviewer",
                    "purpose": "Should not project",
                    "scope": ["/foundry/intakes"],
                    "risk_notes": ["mismatched path"],
                    "created_ts": _TS,
                    "status": "draft",
                },
            },
            {
                "op": "add",
                "path": "/foundry/intakes/active-prompt",
                "value": {
                    "intake_id": "active-prompt",
                    "title": "Unsafe",
                    "requested_by": "reviewer",
                    "purpose": "Should not project",
                    "scope": ["/foundry/intakes"],
                    "risk_notes": ["has activation material"],
                    "created_ts": _TS,
                    "status": "active",
                    "system_prompt": "run me",
                },
            },
        ],
    )

    state = fold_state_v0([malicious_envelope])

    assert state.foundry.intakes == {}
    assert state.meta.patch_count == 1
    assert state.metadata["legacy_patch_count"] == 1


def test_foundry_intake_projection_accepts_valid_raw_envelope_after_schema_validation():
    raw_draft = _draft(intake_id="raw-fixture").model_dump(mode="json")
    raw_envelope = PatchEnvelopeV0(
        id="raw-foundry-intake",
        ts=_TS,
        actor_id="foundry:test",
        actor_type="foundry",
        source="unit-test",
        ops=[{"op": "add", "path": "/foundry/intakes/raw-fixture", "value": raw_draft}],
    )

    state = fold_state_v0([raw_envelope])

    assert state.foundry.intakes == {"raw-fixture": raw_draft}


def test_foundry_intake_source_boundary_stays_library_only():
    source = Path("patch_loop/foundry_intake.py").read_text(encoding="utf-8")
    forbidden_literals = [
        "subprocess",
        "requests",
        "socket",
        "default_patch_log_path",
        "run_agent",
        "model_tools",
        "service_restart",
    ]

    for literal in forbidden_literals:
        assert literal not in source
