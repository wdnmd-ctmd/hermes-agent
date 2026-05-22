from __future__ import annotations

import json
from pathlib import Path

from patch_loop import (
    HIVEMIND_CLAIMS_REGION,
    HiveMindClaimQueryReport,
    HiveMindClaimSummary,
    OntologyClaim,
    PrimaryStateJournal,
    hivemind_claim_query_json_schema,
    hivemind_claim_summary_json_schema,
    ontology_claim_to_patch,
    query_hivemind_claims,
    summarize_hivemind_claims,
)

_TS = "2026-05-05T20:00:00Z"


def _claim(
    claim_id: str,
    *,
    subject: str = "ask",
    predicate: str = "claims",
    object_value: str = "Agent State Kernel",
    statement: str = "ASK is a governed Agent State Kernel.",
    evidence_refs: list[str] | None = None,
    confidence: float = 0.91,
    provenance: str = "session:orobas-hivemind-plan",
    created_ts: str = _TS,
    freshness_ts: str | None = None,
) -> OntologyClaim:
    return OntologyClaim(
        claim_id=claim_id,
        subject_entity_id=subject,
        predicate=predicate,
        object_value=object_value,
        statement=statement,
        evidence_refs=evidence_refs or ["session-transcript"],
        provenance=provenance,
        asserted_by="orobas",
        created_ts=created_ts,
        freshness_ts=freshness_ts,
        confidence=confidence,
    )


def _write_claims(journal: Path, *claims: OntologyClaim) -> None:
    store = PrimaryStateJournal(journal)
    for index, claim in enumerate(claims):
        store.append(ontology_claim_to_patch(claim, ts=f"2026-05-05T20:00:{index:02d}Z", actor_id="orobas"))


def test_public_hivemind_query_exports() -> None:
    import patch_loop
    import patch_loop.ontology_query as query_module

    exported = (
        "HiveMindClaimSummary",
        "HiveMindClaimQueryReport",
        "summarize_hivemind_claims",
        "query_hivemind_claims",
        "hivemind_claim_summary_json_schema",
        "hivemind_claim_query_json_schema",
    )
    for name in exported:
        assert getattr(patch_loop, name) is getattr(query_module, name)
        assert name in patch_loop.__all__


def test_summarize_hivemind_claims_returns_confidence_source_freshness_and_omits_raw_payload(tmp_path: Path) -> None:
    journal = tmp_path / "primary.jsonl"
    _write_claims(
        journal,
        _claim(
            "ASK Kernel Claim",
            statement="ASK is being built as an Agent State Kernel, not a generic agent framework.",
            object_value="Agent State Kernel",
            freshness_ts="2026-05-05T21:00:00Z",
            confidence=0.95,
        ),
    )

    report = summarize_hivemind_claims(journal)
    payload = report.model_dump(mode="json")
    rendered = report.model_dump_json()

    assert isinstance(report, HiveMindClaimQueryReport)
    assert report.status == "ready"
    assert report.claim_count == 1
    assert report.journal_count == 1
    assert report.raw_payload_omitted is True
    assert report.proposal_only is True
    assert report.no_canonical_fact_promotion is True
    assert report.claims[0] == HiveMindClaimSummary(
        claim_id="ask-kernel-claim",
        path=f"{HIVEMIND_CLAIMS_REGION}/ask-kernel-claim",
        status="proposed",
        subject_entity_id="ask",
        predicate="claims",
        evidence_count=1,
        confidence=0.95,
        source="session:orobas-hivemind-plan",
        freshness="2026-05-05T21:00:00Z",
    )
    assert payload["claims"][0]["confidence"] == 0.95
    assert payload["claims"][0]["source"] == "session:orobas-hivemind-plan"
    assert payload["claims"][0]["freshness"] == "2026-05-05T21:00:00Z"
    assert "Agent State Kernel, not a generic agent framework" not in rendered
    assert "object_value" not in rendered
    assert "statement" not in rendered


def test_summarize_hivemind_claims_filters_without_leaking_non_matching_payloads(tmp_path: Path) -> None:
    journal = tmp_path / "primary.jsonl"
    _write_claims(
        journal,
        _claim("ASK Kernel Claim", statement="ASK kernel statement", object_value="kernel"),
        _claim(
            "Grok Research Claim",
            subject="grok",
            predicate="supports",
            object_value="research scout",
            statement="Grok supports hostile-source narrative scouting.",
            provenance="session:grok-research",
            confidence=0.77,
        ),
    )

    by_subject = summarize_hivemind_claims(journal, subject_entity_id="grok")
    by_query = summarize_hivemind_claims(journal, query="hostile-source")
    by_id = summarize_hivemind_claims(journal, claim_id="ASK Kernel Claim")

    assert [claim.claim_id for claim in by_subject.claims] == ["grok-research-claim"]
    assert by_subject.claims[0].source == "session:grok-research"
    assert by_subject.claims[0].freshness == _TS
    assert [claim.claim_id for claim in by_query.claims] == ["grok-research-claim"]
    assert [claim.claim_id for claim in by_id.claims] == ["ask-kernel-claim"]
    assert "hostile-source narrative scouting" not in by_subject.model_dump_json()


def test_query_hivemind_claims_is_explicit_read_only_query_entrypoint(tmp_path: Path) -> None:
    journal = tmp_path / "primary.jsonl"
    _write_claims(
        journal,
        _claim("ASK Kernel Claim", statement="ASK kernel raw statement", object_value="kernel raw object"),
        _claim(
            "Grok Research Claim",
            subject="grok",
            predicate="supports",
            object_value="research scout raw object",
            statement="Grok raw statement should not render.",
            provenance="session:grok-research",
            confidence=0.77,
        ),
    )

    queried = query_hivemind_claims(journal, subject_entity_id="grok")
    summarized = summarize_hivemind_claims(journal, subject_entity_id="grok")
    rendered = queried.model_dump_json()

    assert queried == summarized
    assert queried.status == "ready"
    assert queried.claim_count == 1
    assert [claim.claim_id for claim in queried.claims] == ["grok-research-claim"]
    assert queried.read_only_projection is True
    assert queried.raw_payload_omitted is True
    assert "raw statement" not in rendered
    assert "raw object" not in rendered


def test_summarize_hivemind_claims_blocks_malformed_slug_filters_without_widening(tmp_path: Path) -> None:
    journal = tmp_path / "primary.jsonl"
    _write_claims(journal, _claim("ASK Kernel Claim"))

    bad_claim_filter = summarize_hivemind_claims(journal, claim_id="!!!")
    bad_subject_filter = summarize_hivemind_claims(journal, subject_entity_id="../ask")
    tilde_claim_filter = summarize_hivemind_claims(journal, claim_id="~ask")
    tilde_subject_filter = summarize_hivemind_claims(journal, subject_entity_id="~ask")

    assert bad_claim_filter.status == "blocked"
    assert bad_claim_filter.claim_count == 0
    assert bad_claim_filter.claims == []
    assert bad_claim_filter.blockers == ["invalid_claim_id_filter"]
    assert bad_subject_filter.status == "blocked"
    assert bad_subject_filter.claim_count == 0
    assert bad_subject_filter.claims == []
    assert bad_subject_filter.blockers == ["invalid_subject_entity_id_filter"]
    assert tilde_claim_filter.status == "blocked"
    assert tilde_claim_filter.claim_count == 0
    assert tilde_claim_filter.claims == []
    assert tilde_claim_filter.blockers == ["invalid_claim_id_filter"]
    assert tilde_subject_filter.status == "blocked"
    assert tilde_subject_filter.claim_count == 0
    assert tilde_subject_filter.claims == []
    assert tilde_subject_filter.blockers == ["invalid_subject_entity_id_filter"]


def test_summarize_hivemind_claims_blocks_non_string_predicate_and_query_filters(tmp_path: Path) -> None:
    journal = tmp_path / "primary.jsonl"
    _write_claims(journal, _claim("ASK Kernel Claim"))

    bad_predicate_filter = summarize_hivemind_claims(journal, predicate=42)  # type: ignore[arg-type]
    bad_query_filter = summarize_hivemind_claims(journal, query={"text": "ASK"})  # type: ignore[arg-type]

    assert bad_predicate_filter.status == "blocked"
    assert bad_predicate_filter.claim_count == 0
    assert bad_predicate_filter.claims == []
    assert bad_predicate_filter.blockers == ["invalid_predicate_filter"]
    assert bad_query_filter.status == "blocked"
    assert bad_query_filter.claim_count == 0
    assert bad_query_filter.claims == []
    assert bad_query_filter.blockers == ["invalid_query_filter"]


def test_summarize_hivemind_claims_blocks_blank_explicit_filters(tmp_path: Path) -> None:
    journal = tmp_path / "primary.jsonl"
    _write_claims(journal, _claim("ASK Kernel Claim"))

    cases = (
        (summarize_hivemind_claims(journal, claim_id="   "), "invalid_claim_id_filter"),
        (summarize_hivemind_claims(journal, subject_entity_id="\t"), "invalid_subject_entity_id_filter"),
        (summarize_hivemind_claims(journal, predicate=" "), "invalid_predicate_filter"),
        (summarize_hivemind_claims(journal, query="\n"), "invalid_query_filter"),
    )

    for report, expected_blocker in cases:
        assert report.status == "blocked"
        assert report.claim_count == 0
        assert report.claims == []
        assert report.blockers == [expected_blocker]


def test_summarize_hivemind_claims_redacts_source_envelope_shaped_provenance(tmp_path: Path) -> None:
    journal = tmp_path / "primary.jsonl"
    source_envelope_text = json.dumps(
        {
            "id": "source-event-1",
            "ts": _TS,
            "source": "patch_loop.events",
            "op": "add",
            "path": "/conversation_log/-",
            "value": {"role": "user", "content": "raw transcript locator"},
        },
        sort_keys=True,
    )
    _write_claims(
        journal,
        _claim(
            "Envelope Provenance Claim",
            provenance=source_envelope_text,
            statement="Payload should not render.",
        ),
    )

    report = summarize_hivemind_claims(journal)
    rendered = report.model_dump_json()

    assert report.claims[0].source == "[REDACTED]"
    assert "source-event-1" not in rendered
    assert "raw transcript locator" not in rendered


def test_summarize_hivemind_claims_redacts_source_envelopes_nested_in_lists(tmp_path: Path) -> None:
    journal = tmp_path / "primary.jsonl"
    nested_source_envelope_text = json.dumps(
        {
            "sources": [
                {
                    "id": "nested-source-event-1",
                    "ts": _TS,
                    "source": "patch_loop.events",
                    "op": "add",
                    "path": "/conversation_log/-",
                    "value": {"role": "user", "content": "nested raw transcript locator"},
                }
            ]
        },
        sort_keys=True,
    )
    _write_claims(
        journal,
        _claim(
            "Nested Envelope Provenance Claim",
            provenance=nested_source_envelope_text,
            statement="Payload should not render.",
        ),
    )

    report = summarize_hivemind_claims(journal)
    rendered = report.model_dump_json()

    assert report.claims[0].source == "[REDACTED]"
    assert "nested-source-event-1" not in rendered
    assert "nested raw transcript locator" not in rendered


def test_summarize_hivemind_claims_redacts_top_level_json_list_source_envelopes(tmp_path: Path) -> None:
    journal = tmp_path / "primary.jsonl"
    source_envelope_list_text = json.dumps(
        [
            {
                "id": "list-source-event-1",
                "ts": _TS,
                "source": "patch_loop.events",
                "op": "add",
                "path": "/conversation_log/-",
                "value": {"role": "user", "content": "list raw transcript locator"},
            }
        ],
        sort_keys=True,
    )
    _write_claims(
        journal,
        _claim(
            "List Envelope Provenance Claim",
            provenance=source_envelope_list_text,
            freshness_ts=source_envelope_list_text,
            statement="Payload should not render.",
        ),
    )

    report = summarize_hivemind_claims(journal)
    rendered = report.model_dump_json()

    assert report.claims[0].source == "[REDACTED]"
    assert report.claims[0].freshness == "[REDACTED]"
    assert "list-source-event-1" not in rendered
    assert "list raw transcript locator" not in rendered


def test_summarize_hivemind_claims_redacts_unsafe_predicate_text(tmp_path: Path) -> None:
    journal = tmp_path / "primary.jsonl"
    unsafe_predicate = json.dumps(
        [
            {
                "id": "predicate-source-event-1",
                "ts": _TS,
                "source": "patch_loop.events",
                "op": "add",
                "path": "/conversation_log/-",
                "value": {"content": "predicate raw transcript locator"},
            }
        ],
        sort_keys=True,
    )
    _write_claims(journal, _claim("Unsafe Predicate Claim", predicate=unsafe_predicate))

    report = summarize_hivemind_claims(journal)
    rendered = report.model_dump_json()

    assert report.claims[0].predicate == "[REDACTED]"
    assert "predicate-source-event-1" not in rendered
    assert "predicate raw transcript locator" not in rendered


def test_summarize_hivemind_claims_redacts_v0_and_legacy_source_envelope_shapes(tmp_path: Path) -> None:
    journal = tmp_path / "primary.jsonl"
    v0_envelope_text = json.dumps(
        {
            "id": "v0-envelope-1",
            "ts": _TS,
            "session_id": "session-source-envelope",
            "actor_type": "system",
            "ops": [{"op": "add", "path": "/conversation_log/-", "value": {"content": "v0 raw locator"}}],
        },
        sort_keys=True,
    )
    legacy_envelope_text = json.dumps(
        {
            "source": "legacy.events",
            "op": "add",
            "path": "/conversation_log/-",
        },
        sort_keys=True,
    )
    _write_claims(
        journal,
        _claim("V0 Envelope Shape Claim", provenance=v0_envelope_text, predicate=v0_envelope_text),
        _claim("Legacy Envelope Shape Claim", provenance=legacy_envelope_text, freshness_ts=legacy_envelope_text),
    )

    report = summarize_hivemind_claims(journal)
    rendered = report.model_dump_json()

    assert [claim.source for claim in report.claims] == ["[REDACTED]", "[REDACTED]"]
    assert report.claims[0].predicate == "[REDACTED]"
    assert report.claims[1].freshness == "[REDACTED]"
    assert "v0-envelope-1" not in rendered
    assert "session-source-envelope" not in rendered
    assert "v0 raw locator" not in rendered
    assert "legacy.events" not in rendered


def test_summarize_hivemind_claims_redacts_secret_like_identifiers_and_filter_echoes(tmp_path: Path) -> None:
    journal = tmp_path / "primary.jsonl"
    _write_claims(
        journal,
        _claim(
            "secret token value",
            subject="api key prod",
            statement="Identifier fields should not leak through summaries.",
        ),
    )

    report = summarize_hivemind_claims(journal)
    filtered = summarize_hivemind_claims(journal, claim_id="secret-token-value", subject_entity_id="api-key-prod")
    rendered = report.model_dump_json() + filtered.model_dump_json()

    assert report.claims[0].claim_id == "[REDACTED]"
    assert report.claims[0].path == f"{HIVEMIND_CLAIMS_REGION}/[REDACTED]"
    assert report.claims[0].subject_entity_id == "[REDACTED]"
    assert filtered.filters == {"claim_id": "[REDACTED]", "subject_entity_id": "[REDACTED]"}
    assert "secret-token-value" not in rendered
    assert "api-key-prod" not in rendered


def test_summarize_hivemind_claims_redacts_secret_like_sources_and_reports_safe_blockers(tmp_path: Path) -> None:
    journal = tmp_path / "primary.jsonl"
    _write_claims(
        journal,
        _claim(
            "Unsafe Source Claim",
            provenance="Bearer secret-token-value from source transcript",
            statement="Payload should not render.",
        ),
    )

    invalid_journal = tmp_path / "invalid.jsonl"
    invalid_journal.write_text('{"id":"secret-token-value"}\n', encoding="utf-8")

    report = summarize_hivemind_claims(journal)
    blocked = summarize_hivemind_claims(invalid_journal)

    assert report.claims[0].source == "[REDACTED]"
    assert "secret-token-value" not in report.model_dump_json()
    assert blocked.status == "blocked"
    assert blocked.claim_count == 0
    assert blocked.raw_payload_omitted is True
    assert all("secret-token-value" not in blocker for blocker in blocked.blockers)


def test_hivemind_query_schemas_and_source_boundary() -> None:
    import patch_loop.ontology_query as query_module

    summary_schema = hivemind_claim_summary_json_schema()
    report_schema = hivemind_claim_query_json_schema()

    assert summary_schema["properties"]["confidence"]["minimum"] == 0
    assert summary_schema["properties"]["confidence"]["maximum"] == 1
    assert "source" in summary_schema["required"]
    assert "freshness" in summary_schema["required"]
    assert report_schema["properties"]["summary"] == summary_schema
    report_model_schema = report_schema["properties"]["report"]
    assert report_model_schema["properties"]["raw_payload_omitted"]["const"] is True
    assert report_model_schema["$defs"]["HiveMindClaimSummary"]["properties"]["raw_payload_omitted"]["const"] is True
    assert "raw_payload_omitted" in report_model_schema["$defs"]["HiveMindClaimSummary"]["required"]
    for safety_flag in (
        "explicit_journal_path_required",
        "read_only_projection",
        "proposal_only",
        "no_canonical_fact_promotion",
        "raw_payload_omitted",
        "no_default_patch_log_write",
        "no_runtime_switch",
        "no_live_execution",
        "no_service_restart",
    ):
        assert safety_flag in report_model_schema["required"]
        assert report_model_schema["properties"][safety_flag]["const"] is True

    source = Path(query_module.__file__).read_text(encoding="utf-8")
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
        ".append(",
        ".extend(",
    ]
    for token in forbidden:
        assert token not in source
