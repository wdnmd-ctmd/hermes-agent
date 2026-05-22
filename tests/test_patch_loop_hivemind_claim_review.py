from __future__ import annotations

import inspect
from pathlib import Path

from patch_loop import (
    HIVEMIND_CLAIMS_REGION,
    HiveMindClaimReviewCheck,
    HiveMindClaimReviewPacket,
    HiveMindClaimReviewReport,
    OntologyClaim,
    PrimaryStateJournal,
    hivemind_claim_review_json_schema,
    ontology_claim_to_patch,
    review_hivemind_claims,
)

_TS = "2026-05-11T15:00:00Z"


def _claim(
    claim_id: str = "ASK Review Claim",
    *,
    subject: str = "ask",
    predicate: str = "requires_review",
    object_value: str = "raw object should not render",
    statement: str = "raw statement should not render",
    evidence_refs: list[str] | None = None,
    confidence: float = 0.91,
    provenance: str = "patch_loop.test_claim_review",
) -> OntologyClaim:
    return OntologyClaim(
        claim_id=claim_id,
        subject_entity_id=subject,
        predicate=predicate,
        object_value=object_value,
        statement=statement,
        evidence_refs=evidence_refs or ["review-evidence"],
        provenance=provenance,
        asserted_by="orobas",
        created_ts=_TS,
        freshness_ts=_TS,
        confidence=confidence,
    )


def _write_claims(journal: Path, *claims: OntologyClaim) -> None:
    store = PrimaryStateJournal(journal)
    for index, claim in enumerate(claims):
        store.append(ontology_claim_to_patch(claim, ts=f"2026-05-11T15:00:{index:02d}Z", actor_id="orobas"))


def test_public_hivemind_claim_review_exports() -> None:
    import patch_loop
    import patch_loop.ontology_review as review_module

    exported = (
        "HiveMindClaimReviewCheck",
        "HiveMindClaimReviewPacket",
        "HiveMindClaimReviewReport",
        "hivemind_claim_review_json_schema",
        "review_hivemind_claims",
    )
    for name in exported:
        assert getattr(patch_loop, name) is getattr(review_module, name)
        assert name in patch_loop.__all__


def test_review_hivemind_claims_builds_safe_needs_review_packets(tmp_path: Path) -> None:
    journal = tmp_path / "primary.jsonl"
    _write_claims(journal, _claim())

    report = review_hivemind_claims(journal)
    rendered = report.model_dump_json()

    assert isinstance(report, HiveMindClaimReviewReport)
    assert report.status == "ready"
    assert report.packet_count == 1
    assert report.promotion_candidate_count == 0
    assert report.invalid_claim_count == 0
    assert report.canonical_fact_write_allowed is False
    assert report.canonical_fact_promoted is False
    assert report.raw_payload_omitted is True
    assert report.no_journal_append is True
    assert report.no_runtime_switch is True
    assert report.no_live_execution is True
    assert report.no_service_restart is True
    assert len(report.review_hash) == 64

    packet = report.packets[0]
    assert isinstance(packet, HiveMindClaimReviewPacket)
    assert packet.claim_id == "ask-review-claim"
    assert packet.path == f"{HIVEMIND_CLAIMS_REGION}/ask-review-claim"
    assert packet.review_status == "needs_review"
    assert packet.verifier_decision == "needs_review"
    assert packet.blockers == ["awaiting_verifier_decision"]
    assert packet.conflicts == []
    assert packet.promotion_candidate is False
    assert packet.promotion_requires_operator_canary is True
    assert packet.canonical_fact_write_allowed is False
    assert packet.canonical_fact_promoted is False
    assert all(isinstance(check, HiveMindClaimReviewCheck) for check in packet.checks)
    assert "raw statement should not render" not in rendered
    assert "raw object should not render" not in rendered
    assert "statement" not in rendered
    assert "object_value" not in rendered


def test_supported_review_decision_marks_promotion_candidate_without_writing_canonical_fact(tmp_path: Path) -> None:
    journal = tmp_path / "primary.jsonl"
    _write_claims(journal, _claim())
    before_count = PrimaryStateJournal(journal).count()

    report = review_hivemind_claims(journal, verifier_decision="supported")
    after_count = PrimaryStateJournal(journal).count()

    assert before_count == after_count == 1
    assert report.status == "ready"
    assert report.packet_count == 1
    assert report.promotion_candidate_count == 1
    assert report.canonical_fact_write_allowed is False
    assert report.canonical_fact_promoted is False
    assert report.no_journal_append is True
    assert report.packets[0].review_status == "promotion_candidate"
    assert report.packets[0].verifier_decision == "supported"
    assert report.packets[0].blockers == []
    assert report.packets[0].promotion_candidate is True
    assert report.packets[0].promotion_requires_operator_canary is True
    assert report.packets[0].canonical_fact_write_allowed is False
    assert report.packets[0].canonical_fact_promoted is False


def test_contradicted_review_decision_records_conflict_and_blocks_promotion(tmp_path: Path) -> None:
    journal = tmp_path / "primary.jsonl"
    _write_claims(journal, _claim("Contradicted Claim"))

    report = review_hivemind_claims(journal, verifier_decision="contradicted")

    assert report.status == "ready"
    assert report.packet_count == 1
    assert report.promotion_candidate_count == 0
    packet = report.packets[0]
    assert packet.review_status == "blocked"
    assert packet.verifier_decision == "contradicted"
    assert packet.promotion_candidate is False
    assert packet.conflicts == ["claim_contradicted"]
    assert packet.blockers == ["claim_contradicted"]
    assert any(check.detail_code == "verifier_decision_contradicted" for check in packet.checks)


def test_review_packets_omit_provenance_source_values(tmp_path: Path) -> None:
    journal = tmp_path / "primary.jsonl"
    dangerous_source = "candidate_envelope intent_transaction operator signoff source value"
    _write_claims(journal, _claim("Dangerous Source Claim", provenance=dangerous_source))

    report = review_hivemind_claims(journal, verifier_decision="supported")
    rendered = report.model_dump_json()

    assert dangerous_source not in rendered
    assert "candidate_envelope intent_transaction" not in rendered
    assert "source" not in report.packets[0].model_fields_set


def test_review_hivemind_claims_redacts_raw_query_filter_values(tmp_path: Path) -> None:
    journal = tmp_path / "primary.jsonl"
    raw_query = "raw statement should not render"
    _write_claims(journal, _claim(statement=raw_query, object_value="raw object should not render"))

    report = review_hivemind_claims(journal, query=raw_query)
    rendered = report.model_dump_json()

    assert report.status == "ready"
    assert report.packet_count == 1
    assert report.filters == {"query": "present"}
    assert raw_query not in rendered
    assert "raw object should not render" not in rendered


def test_review_hivemind_claims_blocks_malformed_filters_without_widening(tmp_path: Path) -> None:
    journal = tmp_path / "primary.jsonl"
    _write_claims(journal, _claim("ASK Review Claim"))

    report = review_hivemind_claims(journal, subject_entity_id="../ask")

    assert report.status == "blocked"
    assert report.packet_count == 0
    assert report.packets == []
    assert report.promotion_candidate_count == 0
    assert report.blockers == ["invalid_subject_entity_id_filter"]
    assert report.filters == {}
    assert report.raw_payload_omitted is True


def test_review_hash_is_stable_across_equivalent_journal_paths(tmp_path: Path) -> None:
    left = tmp_path / "left.jsonl"
    right = tmp_path / "nested" / "right.jsonl"
    right.parent.mkdir()
    claim = _claim("Stable Review Hash Claim", confidence=0.94)
    _write_claims(left, claim)
    _write_claims(right, claim)

    first = review_hivemind_claims(left, verifier_decision="supported")
    second = review_hivemind_claims(right, verifier_decision="supported")

    assert first.journal_path != second.journal_path
    assert first.journal_hash == second.journal_hash
    assert first.state_hash == second.state_hash
    assert first.review_hash == second.review_hash


def test_review_report_schema_marks_safety_flags_as_constants() -> None:
    schema = hivemind_claim_review_json_schema()
    report_schema = schema["properties"]["report"]
    packet_schema = schema["properties"]["packet"]

    assert report_schema["properties"]["raw_payload_omitted"]["const"] is True
    assert report_schema["properties"]["canonical_fact_write_allowed"]["const"] is False
    assert report_schema["properties"]["canonical_fact_promoted"]["const"] is False
    assert report_schema["properties"]["no_gateway_wiring"]["const"] is True
    assert report_schema["properties"]["no_run_agent_wiring"]["const"] is True
    assert report_schema["properties"]["no_model_tools_wiring"]["const"] is True
    assert "no_gateway_wiring" in report_schema["required"]
    assert "no_run_agent_wiring" in report_schema["required"]
    assert "no_model_tools_wiring" in report_schema["required"]
    assert "gateway_wiring_blocked" not in report_schema["required"]
    assert "agent_runner_wiring_blocked" not in report_schema["required"]
    assert "model_tool_wiring_blocked" not in report_schema["required"]
    assert packet_schema["properties"]["raw_payload_omitted"]["const"] is True
    assert packet_schema["properties"]["canonical_fact_write_allowed"]["const"] is False
    assert packet_schema["properties"]["canonical_fact_promoted"]["const"] is False
    nested_packet_schema = report_schema["$defs"]["HiveMindClaimReviewPacket"]
    assert nested_packet_schema["properties"]["raw_payload_omitted"]["const"] is True
    assert nested_packet_schema["properties"]["canonical_fact_write_allowed"]["const"] is False
    assert nested_packet_schema["properties"]["canonical_fact_promoted"]["const"] is False
    assert "raw_payload_omitted" in nested_packet_schema["required"]
    assert "canonical_fact_write_allowed" in nested_packet_schema["required"]
    assert "canonical_fact_promoted" in nested_packet_schema["required"]


def test_hivemind_claim_review_module_is_library_only() -> None:
    import patch_loop.ontology_review as review_module

    source = inspect.getsource(review_module)
    forbidden = (
        "PrimaryStateJournal",
        ".append(",
        ".extend(",
        "default_patch_log_path",
        "subprocess",
        "requests.",
        "socket.",
        "os.system",
        "Popen",
        "run_agent",
        "model_tools",
    )
    for marker in forbidden:
        assert marker not in source
