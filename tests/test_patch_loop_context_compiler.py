from __future__ import annotations

from pathlib import Path

import pytest

from patch_loop import (
    ContextContradiction,
    ContextPage,
    ContextPageType,
    ContextProjectionRequest,
    compile_context_pack,
    context_compiler_json_schema,
)

_TS = "2026-05-11T04:00:00Z"


def _page(
    page_id: str,
    *,
    summary: str | None = None,
    scope: str = "ask",
    token_estimate: int = 10,
    confidence: float = 0.9,
    freshness_ts: str = _TS,
    tags: list[str] | None = None,
    contradicts: list[str] | None = None,
) -> ContextPage:
    return ContextPage(
        page_id=page_id,
        page_type=ContextPageType.ONTOLOGY_REGION,
        summary=summary or f"Summary for {page_id}",
        pointer=f"/hivemind/claims/{page_id}",
        source="unit:test-context-compiler",
        page_hash=(page_id.replace("-", "") + "0" * 64)[:64],
        confidence=confidence,
        freshness_ts=freshness_ts,
        scope=scope,
        token_estimate=token_estimate,
        tags=tags or ["ask"],
        metadata={"safe": True},
        contradicts=contradicts or [],
    )


def _request(**overrides: object) -> ContextProjectionRequest:
    payload = {
        "objective": "Continue ASK/Hive-Mind/Foundry work without prompt pollution.",
        "agent_id": "orobas",
        "tenant_id": "local-dev",
        "requested_scopes": ["ask"],
        "allowed_scopes": ["ask", "hivemind"],
        "token_budget": 50,
        "max_pages": 8,
        "required_tags": [],
    }
    payload.update(overrides)
    return ContextProjectionRequest(**payload)


def test_context_pack_filters_by_requested_and_allowed_scopes_without_raw_global_dump() -> None:
    pages = [
        _page("ask-kernel", scope="ask"),
        _page("private-side-channel", summary="do not leak this private payload", scope="private"),
        _page("hivemind-out-of-request", scope="hivemind"),
    ]

    pack = compile_context_pack(_request(requested_scopes=["ask"], allowed_scopes=["ask", "hivemind"]), pages)
    rendered = pack.model_dump_json()

    assert pack.status == "ready"
    assert [page.page_id for page in pack.included_pages] == ["ask-kernel"]
    assert {item.page_id: item.reason for item in pack.excluded_pages} == {
        "private-side-channel": "scope_not_allowed",
        "hivemind-out-of-request": "scope_not_requested",
    }
    assert pack.raw_global_graph_omitted is True
    assert pack.permission_filtered is True
    assert "do not leak this private payload" not in rendered


def test_context_pack_enforces_token_budget_by_rank_and_records_safe_exclusions() -> None:
    pages = [
        _page("low-confidence", token_estimate=12, confidence=0.1, freshness_ts="2026-05-11T04:00:00Z"),
        _page("fresh-high-confidence", token_estimate=12, confidence=0.99, freshness_ts="2026-05-11T05:00:00Z"),
        _page("older-high-confidence", token_estimate=12, confidence=0.98, freshness_ts="2026-05-11T03:00:00Z"),
    ]

    pack = compile_context_pack(_request(token_budget=24), pages)

    assert [page.page_id for page in pack.included_pages] == ["fresh-high-confidence", "older-high-confidence"]
    assert pack.total_estimated_tokens == 24
    assert [(item.page_id, item.reason) for item in pack.excluded_pages] == [("low-confidence", "token_budget_exceeded")]
    assert all(page.summary and page.pointer and page.page_hash and page.source for page in pack.included_pages)


def test_context_pack_hash_is_deterministic_across_equivalent_page_ordering() -> None:
    pages = [
        _page("alpha", confidence=0.8, freshness_ts="2026-05-11T01:00:00Z"),
        _page("beta", confidence=0.95, freshness_ts="2026-05-11T02:00:00Z"),
        _page("gamma", confidence=0.95, freshness_ts="2026-05-11T02:00:00Z"),
    ]

    first = compile_context_pack(_request(), pages)
    second = compile_context_pack(_request(), list(reversed(pages)))

    assert [page.page_id for page in first.included_pages] == ["beta", "gamma", "alpha"]
    assert second.included_pages == first.included_pages
    assert second.pack_hash == first.pack_hash
    assert first.pack_id == f"context-pack-{first.pack_hash[:16]}"


def test_context_pack_surfaces_explicit_contradictions_without_promoting_facts() -> None:
    pack = compile_context_pack(
        _request(token_budget=50),
        [
            _page("ask-is-state-kernel", contradicts=["ask-is-just-rag"], confidence=0.94),
            _page("ask-is-just-rag", confidence=0.2),
        ],
    )

    assert pack.unresolved_contradictions == [
        ContextContradiction(
            source_page_id="ask-is-state-kernel",
            target_page_id="ask-is-just-rag",
            target_included=True,
            status="unresolved",
        )
    ]
    assert pack.no_canonical_fact_promotion is True
    assert pack.proposal_context_only is True


def test_context_pack_blocks_sensitive_pointers_even_when_scope_is_allowed() -> None:
    pages = [
        _page("safe-ask", summary="Safe summary", scope="ask"),
        _page(
            "secret-config",
            summary="raw password shaped value should never appear",
            scope="ask",
        ).model_copy(update={"pointer": "/config/secrets/provider-token"}),
    ]

    pack = compile_context_pack(_request(token_budget=50), pages)
    rendered = pack.model_dump_json()

    assert [page.page_id for page in pack.included_pages] == ["safe-ask"]
    assert [(item.page_id, item.reason) for item in pack.excluded_pages] == [
        ("redacted-page", "sensitive_pointer_blocked")
    ]
    assert "secret-config" not in rendered
    assert "raw password shaped value" not in rendered
    assert "/config/secrets/provider-token" not in rendered


def test_context_pack_blocks_sensitive_output_fields_before_rendering() -> None:
    raw_source_envelope = '{"source":"operator","op":"add","path":"/hivemind/claims/raw","value":{"payload":"raw"}}'
    dangerous_marker_text = "candidate_envelope signoff authorization token credential should not render"
    pages = [
        _page("safe-ask", summary="Safe summary", scope="ask"),
        _page(
            "token-bearing-page-id",
            summary=f"{dangerous_marker_text} {raw_source_envelope}",
            scope="ask-secret-token",
        ).model_copy(
            update={
                "source": raw_source_envelope,
                "freshness_ts": dangerous_marker_text,
                "tags": ["ask", dangerous_marker_text],
                "contradicts": [dangerous_marker_text],
            }
        ),
    ]

    pack = compile_context_pack(_request(token_budget=50), pages)
    rendered = pack.model_dump_json()

    assert [page.page_id for page in pack.included_pages] == ["safe-ask"]
    assert [(item.page_id, item.reason, item.scope) for item in pack.excluded_pages] == [
        ("redacted-page", "sensitive_output_blocked", "[REDACTED]")
    ]
    assert "token-bearing-page-id" not in rendered
    assert "ask-secret-token" not in rendered
    assert dangerous_marker_text not in rendered
    assert raw_source_envelope not in rendered
    assert "candidate_envelope" not in rendered
    assert "signoff" not in rendered
    assert "authorization" not in rendered
    assert "credential" not in rendered


def test_context_pack_treats_naive_freshness_timestamps_as_utc(monkeypatch: pytest.MonkeyPatch) -> None:
    import time

    monkeypatch.setenv("TZ", "Pacific/Honolulu")
    if hasattr(time, "tzset"):
        time.tzset()
    try:
        pack = compile_context_pack(
            _request(token_budget=1),
            [
                _page("aware-newer", token_estimate=1, confidence=0.9, freshness_ts="2026-05-11T10:00:00Z"),
                _page("naive-older", token_estimate=1, confidence=0.9, freshness_ts="2026-05-11T05:00:00"),
            ],
        )
    finally:
        monkeypatch.setenv("TZ", "UTC")
        if hasattr(time, "tzset"):
            time.tzset()

    assert [page.page_id for page in pack.included_pages] == ["aware-newer"]
    assert [(item.page_id, item.reason) for item in pack.excluded_pages] == [
        ("naive-older", "token_budget_exceeded")
    ]


def test_context_pack_revalidates_mutated_model_instances_at_boundary() -> None:
    valid_page = _page("mutated", token_estimate=1)
    mutated_negative_tokens = valid_page.model_copy(update={"token_estimate": -100})
    mutated_bad_metadata = valid_page.model_copy(update={"metadata": {"bad": {"set"}}})

    with pytest.raises(ValueError, match="token_estimate"):
        compile_context_pack(_request(), [mutated_negative_tokens])

    with pytest.raises(ValueError, match="metadata must be JSON-compatible"):
        compile_context_pack(_request(), [mutated_bad_metadata])


def test_context_pack_blocks_uri_and_home_secret_pointer_forms() -> None:
    pointers = [
        "env:OPENAI_API_KEY",
        "vault://prod/secret/openai",
        "file:///home/leandro/.ssh/id_rsa",
        "~/.hermes/.env",
        "/home/leandro/.hermes/.env",
        "/memory/private/orobas",
        "/auth/token-store",
    ]
    pages = [
        _page(f"secret-pointer-{index}", summary="raw secret payload must not render", scope="ask").model_copy(
            update={"pointer": pointer}
        )
        for index, pointer in enumerate(pointers)
    ]

    pack = compile_context_pack(_request(token_budget=100), pages)
    rendered = pack.model_dump_json()

    assert pack.included_pages == []
    assert [(item.page_id, item.reason) for item in pack.excluded_pages] == [
        ("redacted-page", "sensitive_pointer_blocked") for _ in range(len(pointers))
    ]
    assert "secret-pointer" not in rendered
    for pointer in pointers:
        assert pointer not in rendered
    assert "raw secret payload" not in rendered


def test_context_pack_requires_json_compatible_metadata_and_rejects_bad_budget() -> None:
    with pytest.raises(ValueError, match="metadata must be JSON-compatible"):
        ContextPage(
            page_id="bad-metadata",
            page_type=ContextPageType.ONTOLOGY_REGION,
            summary="Bad metadata should fail.",
            pointer="/hivemind/claims/bad-metadata",
            source="unit:test-context-compiler",
            page_hash="a" * 64,
            confidence=0.9,
            freshness_ts=_TS,
            scope="ask",
            token_estimate=10,
            tags=["ask"],
            metadata={"bad": {"set"}},
        )

    with pytest.raises(ValueError, match="token_budget must be positive"):
        _request(token_budget=0)


def test_context_compiler_public_exports_and_json_schema() -> None:
    import patch_loop
    import patch_loop.context_compiler as context_module

    exported = (
        "ContextPageType",
        "ContextPage",
        "ContextProjectionRequest",
        "ContextPackPage",
        "ContextPackExclusion",
        "ContextContradiction",
        "ContextPack",
        "compile_context_pack",
        "context_pack_hash",
        "context_compiler_json_schema",
    )
    for name in exported:
        assert getattr(patch_loop, name) is getattr(context_module, name)
        assert name in patch_loop.__all__

    schema = context_compiler_json_schema()
    assert schema["type"] == "object"
    assert schema["additionalProperties"] is False
    assert "ContextProjectionRequest" in schema["$defs"]
    assert "ContextPack" in schema["$defs"]


def test_context_compiler_module_is_library_only() -> None:
    source = Path("patch_loop/context_compiler.py").read_text(encoding="utf-8")
    forbidden = (
        "subprocess",
        "requests.",
        "socket.",
        "PrimaryStateJournal",
        "default_patch_log_path",
        "os.system",
        "run_agent.py",
        "model_tools.py",
        ".write_text(",
        "open(",
    )
    for needle in forbidden:
        assert needle not in source
