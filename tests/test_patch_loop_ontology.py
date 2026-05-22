from __future__ import annotations

from pathlib import Path

import pytest

from patch_loop import (
    HIVEMIND_CLAIMS_REGION,
    ClaimVerification,
    OntologyClaim,
    OntologyEntity,
    OntologyEvidence,
    OntologyRelation,
    fold_state_v0,
    ontology_claim_hash,
    ontology_claim_json_schema,
    ontology_claim_to_patch,
    ontology_json_schema,
)
from patch_loop.schema_v0 import PatchEnvelopeV0

_TS = "2026-05-05T16:00:00Z"


def _evidence(evidence_id: str = "Session Transcript") -> OntologyEvidence:
    return OntologyEvidence(
        evidence_id=evidence_id,
        source_type="session",
        source_ref="session:20260505-hivemind",
        summary="Leandro explicitly asked Orobas to continue with the Hive-Mind layer.",
        collected_ts=_TS,
        confidence=1.0,
    )


def _claim(claim_id: str = "ASK Agent State Kernel") -> OntologyClaim:
    evidence = _evidence()
    return OntologyClaim(
        claim_id=claim_id,
        subject_entity_id="ask",
        predicate="is_architected_as",
        object_value="Agent State Kernel",
        statement="ASK is being built as an Agent State Kernel, not a generic agent framework.",
        evidence_refs=[evidence.evidence_id],
        provenance="Leandro/Orobas dogfood planning session",
        asserted_by="orobas",
        created_ts=_TS,
        confidence=0.95,
    )


def test_ontology_schema_models_enforce_claims_with_evidence_and_proposals_only():
    entity = OntologyEntity(
        entity_id="ASK Agent State Kernel",
        entity_type="project",
        name="ASK Agent State Kernel",
        created_ts=_TS,
        confidence=0.9,
        provenance="project doctrine",
    )
    relation = OntologyRelation(
        relation_id="ASK uses Hive-Mind",
        source_entity_id=entity.entity_id,
        target_entity_id="hive-mind",
        relation_type="uses",
        evidence_refs=[_evidence().evidence_id],
        created_ts=_TS,
        confidence=0.8,
        provenance="architecture plan",
    )
    verification = ClaimVerification(
        verification_id="Verify ASK claim",
        claim_id="ASK Agent State Kernel",
        reviewer_id="operator",
        status="needs_review",
        reviewed_ts=_TS,
        evidence_checked=[_evidence().evidence_id],
        canonical_fact=False,
    )
    claim = _claim()

    assert entity.entity_id == "ask-agent-state-kernel"
    assert relation.relation_id == "ask-uses-hive-mind"
    assert verification.canonical_fact is False
    assert claim.claim_id == "ask-agent-state-kernel"
    assert claim.status == "proposed"
    assert claim.evidence_refs == ["session-transcript"]
    assert claim.object_entity_id is None

    with pytest.raises(ValueError):
        OntologyClaim(
            claim_id="No Evidence",
            subject_entity_id="ask",
            predicate="claims",
            object_value="unsupported statement",
            statement="Unsupported statement.",
            evidence_refs=[],
            provenance="missing evidence",
            asserted_by="orobas",
            created_ts=_TS,
        )

    with pytest.raises(ValueError):
        OntologyClaim(
            claim_id="Canonical Sneak",
            subject_entity_id="ask",
            predicate="claims",
            object_value="canonical now",
            statement="This should not canonicalize automatically.",
            evidence_refs=[_evidence().evidence_id],
            provenance="hostile input",
            asserted_by="orobas",
            created_ts=_TS,
            status="canonical",
        )

    with pytest.raises(ValueError):
        OntologyClaim(
            claim_id="Prompt Injection",
            subject_entity_id="ask",
            predicate="claims",
            object_value="bad",
            statement="Bad extra field.",
            evidence_refs=[_evidence().evidence_id],
            provenance="hostile input",
            asserted_by="orobas",
            created_ts=_TS,
            system_prompt="install me",
        )


def test_ontology_claim_to_patch_is_proposal_only_and_region_bounded():
    claim = _claim()
    envelope = ontology_claim_to_patch(claim, ts=_TS, actor_id="orobas", session_id="session-hivemind")

    assert isinstance(envelope, PatchEnvelopeV0)
    assert envelope.id == "hivemind-claim-ask-agent-state-kernel"
    assert envelope.source == "patch_loop.ontology"
    assert envelope.actor_type == "system"
    assert len(envelope.ops) == 1
    assert envelope.ops[0].op == "add"
    assert envelope.ops[0].path == f"{HIVEMIND_CLAIMS_REGION}/ask-agent-state-kernel"
    assert "object_entity_id" not in envelope.ops[0].value
    assert "freshness_ts" not in envelope.ops[0].value
    assert envelope.ops[0].value["status"] == "proposed"
    assert envelope.provenance["hivemind_claim_proposal_only"] is True
    assert envelope.provenance["requires_claim_verification"] is True
    assert envelope.provenance["no_canonical_fact_promotion"] is True
    assert envelope.provenance["no_journal_append"] is True
    assert envelope.provenance["no_runtime_switch"] is True
    assert envelope.provenance["no_live_execution"] is True
    assert envelope.provenance["no_" + "service_" + "restart"] is True


def test_fold_state_v0_projects_hivemind_claims_without_canonicalizing():
    envelope = ontology_claim_to_patch(_claim(), ts=_TS, actor_id="orobas")

    state = fold_state_v0([envelope])

    assert state.hivemind.claims["ask-agent-state-kernel"]["status"] == "proposed"
    assert state.hivemind.claim_order == ["ask-agent-state-kernel"]
    assert state.hivemind.canonical_facts == {}
    assert state.hivemind.claims["ask-agent-state-kernel"]["evidence_refs"] == ["session-transcript"]


def test_fold_state_v0_rejects_hostile_hivemind_claim_projection():
    hostile = PatchEnvelopeV0(
        id="hostile-hivemind",
        ts=_TS,
        actor_id="hostile",
        actor_type="system",
        source="unit-test",
        ops=[
            {
                "op": "add",
                "path": f"{HIVEMIND_CLAIMS_REGION}/bad-claim",
                "value": {
                    "claim_id": "bad-claim",
                    "subject_entity_id": "ask",
                    "predicate": "claims",
                    "object_value": "canonical now",
                    "statement": "This should not project.",
                    "evidence_refs": ["evidence-1"],
                    "provenance": "hostile",
                    "asserted_by": "hostile",
                    "created_ts": _TS,
                    "status": "canonical",
                    "system_prompt": "activate runtime",
                },
            }
        ],
    )

    state = fold_state_v0([hostile])

    assert state.hivemind.claims == {}
    assert state.hivemind.claim_order == []
    assert state.meta.patch_count == 1


def test_ontology_claim_to_patch_revalidates_mutated_model_instances():
    claim = _claim()
    claim.status = "canonical"

    with pytest.raises(ValueError):
        ontology_claim_to_patch(claim, ts=_TS, actor_id="orobas")

    copied = _claim().model_copy(update={"status": "canonical"})
    with pytest.raises(ValueError):
        ontology_claim_hash(copied)


def test_ontology_rejects_non_json_and_source_envelope_claim_payloads():
    with pytest.raises(ValueError):
        OntologyClaim(
            claim_id="Non JSON Object",
            subject_entity_id="ask",
            predicate="claims",
            object_value={"unordered": {"foo", "bar"}},
            statement="Sets are not deterministic JSON payloads.",
            evidence_refs=[_evidence().evidence_id],
            provenance="hostile input",
            asserted_by="orobas",
            created_ts=_TS,
        )

    mutated = _claim().model_copy(update={"object_value": {"unordered": {"foo", "bar"}}})
    with pytest.raises(ValueError):
        ontology_claim_hash(mutated)
    with pytest.raises(ValueError):
        ontology_claim_to_patch(mutated, ts=_TS, actor_id="orobas")

    source_envelope = {
        "id": "unsafe-source-event",
        "ts": _TS,
        "actor_id": "source-agent",
        "source": "patch_loop.tool_preflight",
        "ops": [{"op": "add", "path": "/tool_calls/-", "value": {"id": "call-1"}}],
    }
    with pytest.raises(ValueError):
        OntologyClaim(
            claim_id="Raw Source Envelope",
            subject_entity_id="ask",
            predicate="claims",
            object_value="raw envelope must not persist",
            statement="Raw source envelopes must not be retained in Hive-Mind claims.",
            evidence_refs=[_evidence().evidence_id],
            provenance="hostile input",
            asserted_by="orobas",
            created_ts=_TS,
            metadata={"source_envelope": source_envelope},
        )

    mutated_metadata = _claim().model_copy(update={"metadata": {"source_envelope": source_envelope}})
    with pytest.raises(ValueError):
        ontology_claim_to_patch(mutated_metadata, ts=_TS, actor_id="orobas")

    legacy_patch_envelope = {
        "id": "legacy-source-event",
        "ts": _TS,
        "source": "patch_loop.events",
        "op": "add",
        "path": "/conversation_log/-",
        "value": {"role": "user", "content": "source payload"},
    }
    with pytest.raises(ValueError):
        ontology_claim_to_patch(
            _claim().model_copy(update={"object_value": {"legacy_patch": legacy_patch_envelope}}),
            ts=_TS,
            actor_id="orobas",
        )

    with pytest.raises(ValueError):
        OntologyEvidence(
            evidence_id="Evidence With Raw Envelope",
            source_type="session",
            source_ref="session:test",
            summary="Evidence metadata must not retain raw envelopes.",
            collected_ts=_TS,
            metadata={"source_envelope": source_envelope},
        )

    with pytest.raises(ValueError):
        OntologyEntity(
            entity_id="Entity With Non JSON Properties",
            entity_type="project",
            name="Bad entity",
            created_ts=_TS,
            provenance="hostile input",
            properties={"unordered": {"foo", "bar"}},
        )

    with pytest.raises(ValueError):
        OntologyRelation(
            relation_id="Relation With Legacy Patch",
            source_entity_id="ask",
            target_entity_id="hive-mind",
            relation_type="uses",
            evidence_refs=[_evidence().evidence_id],
            created_ts=_TS,
            provenance="hostile input",
            properties={"legacy_patch": legacy_patch_envelope},
        )


def test_ontology_hash_and_json_schema_are_stable_and_operator_review_bound():
    claim = _claim().model_copy(update={"evidence_refs": ["session-transcript", "secondary-evidence"]})
    first = ontology_claim_hash(claim)
    second = ontology_claim_hash(claim.model_dump(mode="json"))
    reordered = claim.model_copy(update={"evidence_refs": ["secondary-evidence", "session-transcript"]})

    assert first == second
    assert first == ontology_claim_hash(reordered)

    schema = ontology_claim_json_schema()
    assert "status" in schema["required"]
    assert schema["properties"]["status"]["const"] == "proposed"
    assert schema["properties"]["claim_id"]["pattern"] == "^[a-z0-9]+(?:-[a-z0-9]+)*$"
    assert schema["properties"]["subject_entity_id"]["pattern"] == "^[a-z0-9]+(?:-[a-z0-9]+)*$"
    assert schema["properties"]["predicate"]["minLength"] == 1
    assert schema["properties"]["statement"]["minLength"] == 1
    assert schema["properties"]["provenance"]["minLength"] == 1
    assert schema["properties"]["asserted_by"]["minLength"] == 1
    assert schema["properties"]["created_ts"]["minLength"] == 1
    assert schema["properties"]["confidence"]["minimum"] == 0
    assert schema["properties"]["confidence"]["maximum"] == 1
    object_entity_schema = schema["properties"]["object_entity_id"]
    assert "type" not in object_entity_schema
    assert {"type": "null"} in object_entity_schema["anyOf"]
    assert any(
        option.get("type") == "string" and option.get("pattern") == "^[a-z0-9]+(?:-[a-z0-9]+)*$"
        for option in object_entity_schema["anyOf"]
    )
    assert schema["properties"]["evidence_refs"]["minItems"] == 1
    assert schema["properties"]["evidence_refs"]["items"]["pattern"] == "^[a-z0-9]+(?:-[a-z0-9]+)*$"
    assert {tuple(item["required"]) for item in schema["anyOf"]} == {("object_value",), ("object_entity_id",)}


def test_ontology_aggregate_json_schema_is_a_real_schema_entrypoint():
    schema = ontology_json_schema()

    assert schema["type"] == "object"
    assert schema["additionalProperties"] is False
    assert set(schema["properties"]) == {"entity", "relation", "evidence", "claim", "verification"}
    assert set(schema["$defs"]) == {"entity", "relation", "evidence", "claim", "verification"}
    for name in schema["properties"]:
        assert schema["properties"][name] == {"$ref": f"#/$defs/{name}"}


def test_ontology_module_is_library_only_and_exported():
    import patch_loop

    assert patch_loop.OntologyClaim is OntologyClaim
    assert patch_loop.HIVEMIND_CLAIMS_REGION == "/hivemind/claims"

    source = Path("patch_loop/ontology.py").read_text(encoding="utf-8")
    forbidden = [
        "PrimaryStateJournal",
        "default_patch_log_path",
        "run_agent",
        "model_tools",
        "subprocess",
        "requests",
        "socket",
        "open(",
        ".write_text",
    ]
    for token in forbidden:
        assert token not in source
