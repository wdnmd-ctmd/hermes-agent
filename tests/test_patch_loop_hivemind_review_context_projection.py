from __future__ import annotations

import json
from pathlib import Path

from patch_loop import (
    ContextPage,
    ContextPageType,
    ContextProjectionRequest,
    OntologyClaim,
    PrimaryStateJournal,
    compile_hivemind_review_context_pack,
    hivemind_review_packets_to_context_pages,
    load_primary_state,
    ontology_claim_to_patch,
    review_hivemind_claims,
)

_TS = "2026-05-11T18:30:00Z"


def _claim(
    claim_id: str = "Review Context Claim",
    *,
    subject: str = "ask",
    predicate: str = "requires_context_review",
    object_value: str = "raw object should not render in context",
    statement: str = "raw statement should not render in context",
    confidence: float = 0.92,
    provenance: str = "patch_loop.test_review_context_projection",
) -> OntologyClaim:
    return OntologyClaim(
        claim_id=claim_id,
        subject_entity_id=subject,
        predicate=predicate,
        object_value=object_value,
        statement=statement,
        evidence_refs=["review-context-evidence"],
        provenance=provenance,
        asserted_by="orobas",
        created_ts=_TS,
        freshness_ts=_TS,
        confidence=confidence,
    )


def _write_claims(journal: Path, *claims: OntologyClaim) -> None:
    store = PrimaryStateJournal(journal)
    for index, claim in enumerate(claims):
        store.append(ontology_claim_to_patch(claim, ts=f"2026-05-11T18:30:{index:02d}Z", actor_id="orobas"))


def _request(**overrides: object) -> ContextProjectionRequest:
    payload = {
        "objective": "Use reviewed Hive-Mind claim packets as ASK working context.",
        "agent_id": "orobas",
        "tenant_id": "local-dev",
        "requested_scopes": ["hivemind"],
        "allowed_scopes": ["hivemind"],
        "token_budget": 128,
        "max_pages": 8,
        "required_tags": ["claim-review"],
    }
    payload.update(overrides)
    return ContextProjectionRequest(**payload)


def test_hivemind_review_context_projection_public_exports() -> None:
    import patch_loop
    import patch_loop.context_compiler as context_module

    assert ContextPageType.CLAIM_REVIEW_PACKET.value == "claim_review_packet"
    exported = (
        "hivemind_review_packets_to_context_pages",
        "compile_hivemind_review_context_pack",
    )
    for name in exported:
        assert getattr(patch_loop, name) is getattr(context_module, name)
        assert name in patch_loop.__all__

    schema = patch_loop.context_compiler_json_schema()
    assert "claim_review_packet" in schema["$defs"]["ContextPageType"]["enum"]


def test_review_packets_convert_to_safe_context_pages_without_raw_claim_payloads(tmp_path: Path) -> None:
    journal = tmp_path / "primary.jsonl"
    dangerous_source = "candidate_envelope intent_transaction operator signoff raw source should not render"
    _write_claims(journal, _claim(provenance=dangerous_source))
    review = review_hivemind_claims(journal, verifier_decision="supported")

    pages = hivemind_review_packets_to_context_pages(review, scope="hivemind")
    rendered = json.dumps([page.model_dump(mode="json") for page in pages], sort_keys=True)

    assert len(pages) == 1
    page = pages[0]
    assert isinstance(page, ContextPage)
    assert page.page_type is ContextPageType.CLAIM_REVIEW_PACKET
    assert page.page_id.startswith("hivemind-review-review-context-claim-")
    assert page.pointer.startswith("/hivemind/claims/review-context-claim/review/")
    assert page.source == "patch_loop.ontology_review"
    assert page.scope == "hivemind"
    assert "claim-review" in page.tags
    assert "proposal-only" in page.tags
    assert "review-status-promotion-candidate" in page.tags
    assert page.metadata["review_hash"] == review.review_hash
    assert page.metadata["claim_id"] == "review-context-claim"
    assert page.metadata["promotion_candidate"] is True
    assert page.metadata["canonical_fact_write_allowed"] is False
    assert page.metadata["canonical_fact_promoted"] is False
    assert page.metadata["raw_payload_omitted"] is True
    assert page.metadata["check_detail_codes"] == [
        "claim_status_proposed",
        "evidence_present",
        "raw_payload_omitted",
        "canonical_fact_promotion_blocked",
        "verifier_decision_supported",
    ]
    assert len(page.page_hash) == 64
    assert "raw statement should not render in context" not in rendered
    assert "raw object should not render in context" not in rendered
    assert dangerous_source not in rendered
    assert "candidate_envelope" not in rendered
    assert "intent_transaction" not in rendered
    assert "signoff" not in rendered
    assert "statement" not in rendered
    assert "object_value" not in rendered


def test_review_context_pages_redact_dangerous_freeform_packet_fields(tmp_path: Path) -> None:
    journal = tmp_path / "primary.jsonl"
    dangerous_predicate = "candidate_envelope intent_transaction operator signoff should not render"
    _write_claims(journal, _claim("Dangerous Predicate Claim", predicate=dangerous_predicate))

    review = review_hivemind_claims(journal, verifier_decision="supported")
    pages = hivemind_review_packets_to_context_pages(review, scope="hivemind")
    rendered = json.dumps([page.model_dump(mode="json") for page in pages], sort_keys=True)

    assert len(pages) == 1
    assert pages[0].metadata["predicate"] == "[REDACTED]"
    assert "[REDACTED]" in pages[0].summary
    assert dangerous_predicate not in rendered
    assert "candidate_envelope" not in rendered
    assert "intent_transaction" not in rendered
    assert "signoff" not in rendered


def test_review_context_pages_redact_dangerous_freshness_on_pack_pages(tmp_path: Path) -> None:
    journal = tmp_path / "primary.jsonl"
    dangerous_freshness = "operator signoff candidate_envelope freshness should not render"
    claim = _claim("Dangerous Freshness Claim")
    claim = claim.model_copy(update={"freshness_ts": dangerous_freshness})
    _write_claims(journal, claim)

    pack = compile_hivemind_review_context_pack(journal, _request(), verifier_decision="supported")
    rendered = pack.model_dump_json()

    assert pack.included_pages[0].freshness_ts == "[REDACTED]"
    assert dangerous_freshness not in rendered
    assert "candidate_envelope" not in rendered
    assert "signoff" not in rendered


def test_review_context_page_identity_ignores_report_level_review_hash(tmp_path: Path) -> None:
    journal = tmp_path / "primary.jsonl"
    _write_claims(journal, _claim("Review Hash Independent Claim"))
    report = review_hivemind_claims(journal, verifier_decision="supported")

    first = hivemind_review_packets_to_context_pages(report)
    second = hivemind_review_packets_to_context_pages(report.model_copy(update={"review_hash": "0" * 64}))

    assert first[0].page_hash == second[0].page_hash
    assert first[0].page_id == second[0].page_id
    assert first[0].pointer == second[0].pointer
    assert first[0].metadata["review_hash"] != second[0].metadata["review_hash"]


def test_review_context_pages_redact_source_envelope_strings_and_review_codes(tmp_path: Path) -> None:
    journal = tmp_path / "primary.jsonl"
    _write_claims(journal, _claim("Envelope String Claim"))
    report_payload = review_hivemind_claims(journal).model_dump(mode="json")
    raw_source_envelope = '{"source":"operator","op":"add","path":"/hivemind/claims/raw","value":{"payload":"raw"}}'
    packet = report_payload["packets"][0]
    packet["claim_id"] = raw_source_envelope
    packet["path"] = f"/hivemind/claims/{raw_source_envelope}"
    packet["subject_entity_id"] = raw_source_envelope
    packet["predicate"] = raw_source_envelope
    packet["freshness"] = raw_source_envelope
    packet["blockers"] = [raw_source_envelope]
    packet["conflicts"] = [raw_source_envelope]
    packet["checks"][0]["detail_code"] = raw_source_envelope

    pages = hivemind_review_packets_to_context_pages(report_payload)
    rendered = json.dumps([page.model_dump(mode="json") for page in pages], sort_keys=True)

    assert len(pages) == 1
    assert pages[0].page_id.startswith("hivemind-review-redacted-claim-")
    assert pages[0].pointer.startswith("/hivemind/claims/redacted-claim/review/")
    assert pages[0].freshness_ts == "[REDACTED]"
    assert pages[0].metadata["subject_entity_id"] == "[REDACTED]"
    assert pages[0].metadata["predicate"] == "[REDACTED]"
    assert pages[0].metadata["check_detail_codes"][0] == "[REDACTED]"
    assert "evidence_present" in pages[0].metadata["check_detail_codes"]
    assert pages[0].metadata["blockers"] == ["[REDACTED]"]
    assert pages[0].metadata["conflicts"] == ["[REDACTED]"]
    assert raw_source_envelope not in rendered
    assert '\\"source\\":\\"operator\\"' not in rendered
    assert '"source":"operator"' not in rendered
    assert '"value":{"payload":"raw"}' not in rendered


def test_review_context_pages_ignore_freeform_packet_path_when_claim_id_is_safe(tmp_path: Path) -> None:
    journal = tmp_path / "primary.jsonl"
    _write_claims(journal, _claim("Safe Claim With Dangerous Path"))
    report_payload = review_hivemind_claims(journal).model_dump(mode="json")
    dangerous_path_tail = '{"source":"operator","op":"add","path":"/hivemind/claims/raw","value":{"payload":"raw"}}'
    packet = report_payload["packets"][0]
    packet["path"] = f"/hivemind/claims/{dangerous_path_tail}"

    pages = hivemind_review_packets_to_context_pages(report_payload)
    rendered = json.dumps([page.model_dump(mode="json") for page in pages], sort_keys=True)

    assert pages[0].metadata["claim_id"] == "safe-claim-with-dangerous-path"
    assert pages[0].metadata["path"] == "/hivemind/claims/safe-claim-with-dangerous-path"
    assert pages[0].pointer.startswith("/hivemind/claims/safe-claim-with-dangerous-path/review/")
    assert dangerous_path_tail not in rendered
    assert "candidate_envelope" not in rendered
    assert "object_value" not in rendered


def test_compile_hivemind_review_context_pack_respects_scope_budget_and_does_not_mutate_journal(tmp_path: Path) -> None:
    journal = tmp_path / "primary.jsonl"
    _write_claims(
        journal,
        _claim("First Review Claim", confidence=0.99),
        _claim("Second Review Claim", confidence=0.98),
    )
    before = load_primary_state(journal)

    pack = compile_hivemind_review_context_pack(
        journal,
        _request(token_budget=32),
        verifier_decision="supported",
        token_estimate_per_packet=16,
    )
    after = load_primary_state(journal)
    rendered = pack.model_dump_json()

    assert before.envelope_count == after.envelope_count == 2
    assert pack.status == "ready"
    assert [page.page_type for page in pack.included_pages] == [
        ContextPageType.CLAIM_REVIEW_PACKET,
        ContextPageType.CLAIM_REVIEW_PACKET,
    ]
    assert pack.total_estimated_tokens == 32
    assert pack.raw_global_graph_omitted is True
    assert pack.permission_filtered is True
    assert pack.proposal_context_only is True
    assert pack.no_canonical_fact_promotion is True
    assert pack.no_journal_append is True
    assert pack.no_runtime_switch is True
    assert pack.no_live_execution is True
    assert "raw statement" not in rendered
    assert "raw object" not in rendered


def test_hivemind_review_context_pack_filters_by_permissions_and_required_tags(tmp_path: Path) -> None:
    journal = tmp_path / "primary.jsonl"
    _write_claims(journal, _claim("Scope Filter Review Claim"))

    pack = compile_hivemind_review_context_pack(
        journal,
        _request(requested_scopes=["ask"], allowed_scopes=["ask", "hivemind"]),
        verifier_decision="supported",
    )

    assert pack.included_pages == []
    assert [(item.reason, item.scope) for item in pack.excluded_pages] == [("scope_not_requested", "hivemind")]


def test_invalid_review_filters_fail_closed_without_echoing_raw_filter_values(tmp_path: Path) -> None:
    journal = tmp_path / "primary.jsonl"
    raw_filter = "../ask/raw statement should not render"
    _write_claims(journal, _claim())

    pack = compile_hivemind_review_context_pack(journal, _request(), subject_entity_id=raw_filter)
    rendered = pack.model_dump_json()

    assert pack.status == "ready"
    assert pack.included_pages == []
    assert pack.excluded_pages == []
    assert raw_filter not in rendered
    assert "raw statement should not render" not in rendered
    assert "invalid_subject_entity_id_filter" not in rendered


def test_review_context_page_hashes_are_stable_across_equivalent_journal_paths(tmp_path: Path) -> None:
    left = tmp_path / "left.jsonl"
    right = tmp_path / "nested" / "right.jsonl"
    right.parent.mkdir()
    claim = _claim("Stable Review Context Claim", confidence=0.97)
    _write_claims(left, claim)
    _write_claims(right, claim)

    first = hivemind_review_packets_to_context_pages(
        review_hivemind_claims(left, verifier_decision="supported"),
        scope="hivemind",
        token_estimate_per_packet=32,
    )
    second = hivemind_review_packets_to_context_pages(
        review_hivemind_claims(right, verifier_decision="supported"),
        scope="ask-review-shadow",
        token_estimate_per_packet=128,
    )

    assert first[0].page_hash == second[0].page_hash
    assert first[0].page_id == second[0].page_id
    assert first[0].pointer == second[0].pointer
    assert first[0].scope != second[0].scope
    assert first[0].token_estimate != second[0].token_estimate


def test_hivemind_review_context_projection_is_library_only() -> None:
    source = Path("patch_loop/context_compiler.py").read_text(encoding="utf-8")
    forbidden = (
        "PrimaryStateJournal",
        "default_patch_log_path",
        "subprocess",
        "requests.",
        "socket.",
        "os.system",
        "Popen",
        "run_agent",
        "model_tools",
        ".write_text(",
        "open(",
    )
    for marker in forbidden:
        assert marker not in source
