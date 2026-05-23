from __future__ import annotations

import json
from copy import deepcopy
from datetime import datetime, timezone
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .canonical import canonical_json, state_hash
from .ontology_review import HiveMindClaimReviewPacket, HiveMindClaimReviewReport, review_hivemind_claims

_REDACTED_CONTEXT_VALUE = "[REDACTED]"
_SENSITIVE_REVIEW_TEXT_MARKERS = (
    "api_key",
    "apikey",
    "auth",
    "authorization",
    "bearer",
    "candidate_envelope",
    "credential",
    "intent_transaction",
    "object_value",
    "operator_signoff",
    "passwd",
    "password",
    "private_key",
    "raw_payload",
    "secret",
    "signoff",
    "statement",
    "token",
)
_SAFE_REVIEW_TEXT_EXACT_ALLOWLIST = {
    "raw_payload_omitted",
}


class ContextPageType(StrEnum):
    USER_PROFILE = "user_profile"
    DURABLE_FACT = "durable_fact"
    SKILL = "skill"
    DOCTRINE = "doctrine"
    SESSION = "session"
    ARTIFACT = "artifact"
    ONTOLOGY_REGION = "ontology_region"
    CLAIM_REVIEW_PACKET = "claim_review_packet"
    SOURCE_DOCUMENT = "source_document"
    CODE_REGION = "code_region"
    EVIDENCE_PACKET = "evidence_packet"
    GENERIC = "generic"


class _ContextCompilerModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ContextPage(_ContextCompilerModel):
    page_id: str
    page_type: ContextPageType = ContextPageType.GENERIC
    summary: str
    pointer: str
    source: str
    page_hash: str
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    freshness_ts: str | None = None
    scope: str
    token_estimate: int = Field(default=1, ge=1)
    tags: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    contradicts: list[str] = Field(default_factory=list)

    @field_validator("page_id", "summary", "pointer", "source", "page_hash", "scope")
    @classmethod
    def _non_empty_string(cls, value: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("context page string fields must be non-empty")
        return value.strip()

    @field_validator("tags", "contradicts")
    @classmethod
    def _normalize_string_list(cls, value: list[str]) -> list[str]:
        normalized: list[str] = []
        for item in value:
            if not isinstance(item, str) or not item.strip():
                raise ValueError("context page lists must contain non-empty strings")
            stripped = item.strip()
            if stripped not in normalized:
                normalized.append(stripped)
        return sorted(normalized)

    @field_validator("metadata")
    @classmethod
    def _metadata_json_compatible(cls, value: dict[str, Any]) -> dict[str, Any]:
        _ensure_json_compatible(value, label="metadata")
        return deepcopy(value)


class ContextProjectionRequest(_ContextCompilerModel):
    objective: str
    agent_id: str
    tenant_id: str
    requested_scopes: list[str]
    allowed_scopes: list[str]
    token_budget: int = 2048
    max_pages: int = 12
    required_tags: list[str] = Field(default_factory=list)

    @field_validator("objective", "agent_id", "tenant_id")
    @classmethod
    def _request_strings(cls, value: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("context projection request strings must be non-empty")
        return value.strip()

    @field_validator("requested_scopes", "allowed_scopes")
    @classmethod
    def _scope_lists(cls, value: list[str]) -> list[str]:
        normalized = _normalize_non_empty_strings(value, label="scopes")
        if not normalized:
            raise ValueError("requested and allowed scopes must be non-empty")
        return normalized

    @field_validator("required_tags")
    @classmethod
    def _tag_list(cls, value: list[str]) -> list[str]:
        return _normalize_non_empty_strings(value, label="required_tags")

    @field_validator("token_budget")
    @classmethod
    def _token_budget_positive(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("token_budget must be positive")
        return value

    @field_validator("max_pages")
    @classmethod
    def _max_pages_positive(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("max_pages must be positive")
        return value


class ContextPackPage(_ContextCompilerModel):
    page_id: str
    page_type: ContextPageType
    summary: str
    pointer: str
    source: str
    page_hash: str
    confidence: float
    freshness_ts: str | None = None
    scope: str
    token_estimate: int
    tags: list[str] = Field(default_factory=list)


class ContextPackExclusion(_ContextCompilerModel):
    page_id: str
    reason: Literal[
        "scope_not_allowed",
        "scope_not_requested",
        "required_tags_missing",
        "sensitive_pointer_blocked",
        "sensitive_output_blocked",
        "token_budget_exceeded",
        "max_pages_exceeded",
    ]
    scope: str | None = None


class ContextContradiction(_ContextCompilerModel):
    source_page_id: str
    target_page_id: str
    target_included: bool
    status: Literal["unresolved"] = "unresolved"


class ContextPack(_ContextCompilerModel):
    status: Literal["ready"] = "ready"
    objective: str
    agent_id: str
    tenant_id: str
    requested_scopes: list[str]
    allowed_scopes: list[str]
    included_pages: list[ContextPackPage] = Field(default_factory=list)
    excluded_pages: list[ContextPackExclusion] = Field(default_factory=list)
    unresolved_contradictions: list[ContextContradiction] = Field(default_factory=list)
    total_estimated_tokens: int = 0
    token_budget: int
    max_pages: int
    pack_id: str
    pack_hash: str
    raw_global_graph_omitted: bool = True
    permission_filtered: bool = True
    proposal_context_only: bool = True
    no_canonical_fact_promotion: bool = True
    no_journal_append: bool = True
    no_runtime_switch: bool = True
    no_live_execution: bool = True

    @model_validator(mode="after")
    def _validate_safety_flags(self) -> "ContextPack":
        if not all(
            (
                self.raw_global_graph_omitted,
                self.permission_filtered,
                self.proposal_context_only,
                self.no_canonical_fact_promotion,
                self.no_journal_append,
                self.no_runtime_switch,
                self.no_live_execution,
            )
        ):
            raise ValueError("context pack safety flags must remain true")
        return self


def compile_context_pack(
    request: ContextProjectionRequest | dict[str, Any],
    pages: list[ContextPage | dict[str, Any]],
) -> ContextPack:
    normalized_request = _revalidate_request(request)
    normalized_pages = [_revalidate_page(page) for page in pages]

    requested_scopes = set(normalized_request.requested_scopes)
    allowed_scopes = set(normalized_request.allowed_scopes)
    required_tags = set(normalized_request.required_tags)

    candidates: list[ContextPage] = []
    exclusions: list[ContextPackExclusion] = []
    for page in normalized_pages:
        if _is_sensitive_pointer(page.pointer):
            exclusions.append(_safe_context_exclusion(page, reason="sensitive_pointer_blocked"))
            continue
        if _has_sensitive_context_output(page):
            exclusions.append(_safe_context_exclusion(page, reason="sensitive_output_blocked"))
            continue
        if page.scope not in allowed_scopes:
            exclusions.append(_safe_context_exclusion(page, reason="scope_not_allowed"))
            continue
        if page.scope not in requested_scopes:
            exclusions.append(_safe_context_exclusion(page, reason="scope_not_requested"))
            continue
        if required_tags and not required_tags.issubset(set(page.tags)):
            exclusions.append(_safe_context_exclusion(page, reason="required_tags_missing"))
            continue
        candidates.append(page)

    included: list[ContextPackPage] = []
    total_tokens = 0
    ranked = sorted(candidates, key=_rank_key)
    for page in ranked:
        if len(included) >= normalized_request.max_pages:
            exclusions.append(ContextPackExclusion(page_id=page.page_id, reason="max_pages_exceeded", scope=page.scope))
            continue
        if total_tokens + page.token_estimate > normalized_request.token_budget:
            exclusions.append(ContextPackExclusion(page_id=page.page_id, reason="token_budget_exceeded", scope=page.scope))
            continue
        included.append(_pack_page(page))
        total_tokens += page.token_estimate

    contradictions = _collect_contradictions(normalized_pages, included, exclusions)
    pack_payload = {
        "status": "ready",
        "objective": normalized_request.objective,
        "agent_id": normalized_request.agent_id,
        "tenant_id": normalized_request.tenant_id,
        "requested_scopes": normalized_request.requested_scopes,
        "allowed_scopes": normalized_request.allowed_scopes,
        "included_pages": [page.model_dump(mode="json") for page in included],
        "excluded_pages": [item.model_dump(mode="json") for item in sorted(exclusions, key=lambda item: (item.reason, item.page_id))],
        "unresolved_contradictions": [item.model_dump(mode="json") for item in contradictions],
        "total_estimated_tokens": total_tokens,
        "token_budget": normalized_request.token_budget,
        "max_pages": normalized_request.max_pages,
        "raw_global_graph_omitted": True,
        "permission_filtered": True,
        "proposal_context_only": True,
        "no_canonical_fact_promotion": True,
        "no_journal_append": True,
        "no_runtime_switch": True,
        "no_live_execution": True,
    }
    digest = state_hash(pack_payload)
    pack_payload["pack_hash"] = digest
    pack_payload["pack_id"] = f"context-pack-{digest[:16]}"
    return ContextPack.model_validate(pack_payload)


def hivemind_review_packets_to_context_pages(
    review_report: HiveMindClaimReviewReport | dict[str, Any],
    *,
    scope: str = "hivemind",
    token_estimate_per_packet: int = 32,
) -> list[ContextPage]:
    normalized_report = _revalidate_hivemind_review_report(review_report)
    normalized_scope = _normalize_single_context_string(scope, label="scope")
    if token_estimate_per_packet <= 0:
        raise ValueError("token_estimate_per_packet must be positive")
    if normalized_report.status != "ready":
        return []
    return [
        _context_page_for_hivemind_review_packet(
            packet,
            review_hash=normalized_report.review_hash,
            scope=normalized_scope,
            token_estimate=token_estimate_per_packet,
        )
        for packet in normalized_report.packets
    ]


def compile_hivemind_review_context_pack(
    journal_path: str | Path,
    request: ContextProjectionRequest | dict[str, Any],
    *,
    claim_id: str | None = None,
    subject_entity_id: str | None = None,
    predicate: str | None = None,
    query: str | None = None,
    verifier_decision: str = "needs_review",
    scope: str = "hivemind",
    token_estimate_per_packet: int = 32,
) -> ContextPack:
    review_report = review_hivemind_claims(
        journal_path,
        claim_id=claim_id,
        subject_entity_id=subject_entity_id,
        predicate=predicate,
        query=query,
        verifier_decision=verifier_decision,
    )
    pages = hivemind_review_packets_to_context_pages(
        review_report,
        scope=scope,
        token_estimate_per_packet=token_estimate_per_packet,
    )
    return compile_context_pack(request, pages)


def context_pack_hash(pack_or_payload: ContextPack | dict[str, Any]) -> str:
    payload = pack_or_payload.model_dump(mode="json") if isinstance(pack_or_payload, ContextPack) else deepcopy(pack_or_payload)
    payload.pop("pack_hash", None)
    payload.pop("pack_id", None)
    return state_hash(payload)


def context_compiler_json_schema() -> dict[str, Any]:
    return {
        "title": "ContextCompilerV0",
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "request": {"$ref": "#/$defs/ContextProjectionRequest"},
            "page": {"$ref": "#/$defs/ContextPage"},
            "pack": {"$ref": "#/$defs/ContextPack"},
        },
        "required": ["request", "page", "pack"],
        "$defs": {
            "ContextPageType": {"enum": [item.value for item in ContextPageType], "type": "string"},
            "ContextPage": ContextPage.model_json_schema(mode="serialization"),
            "ContextProjectionRequest": ContextProjectionRequest.model_json_schema(mode="serialization"),
            "ContextPackPage": ContextPackPage.model_json_schema(mode="serialization"),
            "ContextPackExclusion": ContextPackExclusion.model_json_schema(mode="serialization"),
            "ContextContradiction": ContextContradiction.model_json_schema(mode="serialization"),
            "ContextPack": ContextPack.model_json_schema(mode="serialization"),
        },
    }


def _revalidate_request(request: ContextProjectionRequest | dict[str, Any]) -> ContextProjectionRequest:
    if isinstance(request, ContextProjectionRequest):
        return ContextProjectionRequest.model_validate(request.model_dump(mode="python"))
    return ContextProjectionRequest.model_validate(deepcopy(request))


def _revalidate_page(page: ContextPage | dict[str, Any]) -> ContextPage:
    if isinstance(page, ContextPage):
        return ContextPage.model_validate(page.model_dump(mode="python"))
    return ContextPage.model_validate(deepcopy(page))


def _revalidate_hivemind_review_report(
    review_report: HiveMindClaimReviewReport | dict[str, Any],
) -> HiveMindClaimReviewReport:
    if isinstance(review_report, HiveMindClaimReviewReport):
        return HiveMindClaimReviewReport.model_validate(review_report.model_dump(mode="python"))
    return HiveMindClaimReviewReport.model_validate(deepcopy(review_report))


def _context_page_for_hivemind_review_packet(
    packet: HiveMindClaimReviewPacket,
    *,
    review_hash: str,
    scope: str,
    token_estimate: int,
) -> ContextPage:
    safe_packet = _hivemind_review_packet_safe_payload(packet)
    page_hash = state_hash(
        {
            "kind": ContextPageType.CLAIM_REVIEW_PACKET.value,
            "packet": safe_packet,
        }
    )
    page_id = f"hivemind-review-{safe_packet['claim_id']}-{page_hash[:12]}"
    return ContextPage(
        page_id=page_id,
        page_type=ContextPageType.CLAIM_REVIEW_PACKET,
        summary=_hivemind_review_page_summary(safe_packet),
        pointer=f"{safe_packet['path']}/review/{page_hash[:12]}",
        source="patch_loop.ontology_review",
        page_hash=page_hash,
        confidence=packet.confidence,
        freshness_ts=safe_packet["freshness"],
        scope=scope,
        token_estimate=token_estimate,
        tags=_hivemind_review_page_tags(packet),
        metadata={
            "review_hash": review_hash,
            **safe_packet,
        },
    )


def _hivemind_review_packet_safe_payload(packet: HiveMindClaimReviewPacket) -> dict[str, Any]:
    safe_claim_id = _safe_review_context_identifier(packet.claim_id, fallback="redacted-claim")
    safe_path = f"/hivemind/claims/{safe_claim_id}"
    return {
        "claim_id": safe_claim_id,
        "path": safe_path,
        "claim_status": _safe_review_context_text(packet.claim_status),
        "subject_entity_id": _safe_review_context_text(packet.subject_entity_id),
        "predicate": _safe_review_context_text(packet.predicate),
        "evidence_count": packet.evidence_count,
        "confidence": packet.confidence,
        "freshness": _safe_review_context_text(packet.freshness),
        "verifier_decision": packet.verifier_decision,
        "review_status": packet.review_status,
        "promotion_candidate": packet.promotion_candidate,
        "check_detail_codes": [_safe_review_context_text(check.detail_code) for check in packet.checks],
        "blockers": [_safe_review_context_text(item) for item in packet.blockers],
        "conflicts": [_safe_review_context_text(item) for item in packet.conflicts],
        "raw_payload_omitted": packet.raw_payload_omitted,
        "canonical_fact_write_allowed": packet.canonical_fact_write_allowed,
        "canonical_fact_promoted": packet.canonical_fact_promoted,
        "promotion_requires_operator_canary": packet.promotion_requires_operator_canary,
    }


def _hivemind_review_page_summary(safe_packet: dict[str, Any]) -> str:
    blockers = [str(item) for item in safe_packet.get("blockers", [])]
    conflicts = [str(item) for item in safe_packet.get("conflicts", [])]
    blocker_text = ",".join(blockers) if blockers else "none"
    conflict_text = ",".join(conflicts) if conflicts else "none"
    return (
        f"Hive-Mind claim review packet {safe_packet['claim_id']}: "
        f"subject={safe_packet['subject_entity_id']}; predicate={safe_packet['predicate']}; "
        f"decision={safe_packet['verifier_decision']}; status={safe_packet['review_status']}; "
        f"evidence_count={safe_packet['evidence_count']}; confidence={safe_packet['confidence']:.2f}; "
        f"promotion_candidate={str(safe_packet['promotion_candidate']).lower()}; "
        f"blockers={blocker_text}; conflicts={conflict_text}; "
        "canonical_fact_write_allowed=false; canonical_fact_promoted=false."
    )


def _hivemind_review_page_tags(packet: HiveMindClaimReviewPacket) -> list[str]:
    tags = [
        "ask",
        "hivemind",
        "claim-review",
        "proposal-only",
        f"verifier-{_context_tag_value(packet.verifier_decision)}",
        f"review-status-{_context_tag_value(packet.review_status)}",
    ]
    if packet.promotion_candidate:
        tags.append("promotion-candidate")
    if packet.blockers or packet.conflicts:
        tags.append("blocked")
    return tags


def _context_tag_value(value: str) -> str:
    return value.strip().lower().replace("_", "-")


def _safe_review_context_identifier(value: str, *, fallback: str) -> str:
    safe_value = _safe_review_context_text(value)
    if safe_value == _REDACTED_CONTEXT_VALUE or any(marker in safe_value for marker in ("/", "\\", ".", "~")):
        return fallback
    return safe_value


def _safe_review_context_text(value: Any, *, fallback: str = "unknown") -> str:
    if not isinstance(value, str) or not value.strip():
        return fallback
    text = value.strip()
    if text.lower() in _SAFE_REVIEW_TEXT_EXACT_ALLOWLIST:
        return text
    marker_scan = text.lower().replace("-", "_").replace(" ", "_")
    if any(marker in marker_scan for marker in _SENSITIVE_REVIEW_TEXT_MARKERS) or _looks_like_source_envelope_text(text):
        return _REDACTED_CONTEXT_VALUE
    if len(text) > 160:
        return f"{text[:157]}..."
    return text


def _looks_like_source_envelope_text(text: str) -> bool:
    stripped = text.strip()
    if not (stripped.startswith("{") or stripped.startswith("[")):
        return False
    try:
        parsed = json.loads(stripped)
    except json.JSONDecodeError:
        return False
    return _looks_like_source_envelope_payload(parsed)


def _looks_like_source_envelope_payload(value: Any) -> bool:
    if isinstance(value, list):
        return any(_looks_like_source_envelope_payload(item) for item in value)
    if not isinstance(value, dict):
        return False
    keys = set(value)
    if "ops" in keys and ({"source", "actor_id", "actor_type", "session_id", "run_id", "action"} & keys):
        return True
    if {"source", "op", "path"}.issubset(keys) and value.get("op") in {"add", "replace", "remove", "test"}:
        return True
    if {"op", "path", "value"}.issubset(keys) and ({"source", "id", "ts"} & keys):
        return True
    if "patch" in keys and ({"pre_state_hash", "post_state_hash", "target_path"} & keys):
        return True
    return any(_looks_like_source_envelope_payload(item) for item in value.values())


def _safe_context_exclusion(page: ContextPage, *, reason: Any) -> ContextPackExclusion:
    return ContextPackExclusion(
        page_id=_safe_context_page_id(page.page_id),
        reason=reason,
        scope=_safe_context_scope(page.scope),
    )


def _has_sensitive_context_output(page: ContextPage) -> bool:
    exposed_values: list[Any] = [
        page.page_id,
        page.summary,
        page.source,
        page.page_hash,
        page.scope,
        page.freshness_ts or "",
        *page.tags,
        *page.contradicts,
    ]
    return any(_is_sensitive_context_output_text(value) for value in exposed_values)


def _safe_context_page_id(value: str) -> str:
    if _is_sensitive_context_output_text(value):
        return "redacted-page"
    return _safe_review_context_text(value, fallback="redacted-page")


def _safe_context_scope(value: str | None) -> str | None:
    if value is None:
        return None
    if _is_sensitive_context_output_text(value):
        return _REDACTED_CONTEXT_VALUE
    return _safe_review_context_text(value, fallback="unknown")


def _is_sensitive_context_output_text(value: Any) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    text = value.strip()
    if text.lower() in _SAFE_REVIEW_TEXT_EXACT_ALLOWLIST:
        return False
    marker_scan = text.lower().replace("-", "_").replace(" ", "_")
    return any(marker in marker_scan for marker in _SENSITIVE_REVIEW_TEXT_MARKERS) or _looks_like_source_envelope_text(text)


def _normalize_single_context_string(value: str, *, label: str) -> str:
    return _normalize_non_empty_strings([value], label=label)[0]


def _pack_page(page: ContextPage) -> ContextPackPage:
    return ContextPackPage(
        page_id=page.page_id,
        page_type=page.page_type,
        summary=page.summary,
        pointer=page.pointer,
        source=page.source,
        page_hash=page.page_hash,
        confidence=page.confidence,
        freshness_ts=page.freshness_ts,
        scope=page.scope,
        token_estimate=page.token_estimate,
        tags=list(page.tags),
    )


def _collect_contradictions(
    pages: list[ContextPage],
    included_pages: list[ContextPackPage],
    exclusions: list[ContextPackExclusion],
) -> list[ContextContradiction]:
    page_ids = {page.page_id for page in pages}
    included_ids = {page.page_id for page in included_pages}
    excluded_ids = {item.page_id for item in exclusions}
    contradictions: list[ContextContradiction] = []
    seen: set[tuple[str, str]] = set()
    for page in pages:
        if page.page_id not in included_ids:
            continue
        for target in page.contradicts:
            if target not in page_ids and target not in excluded_ids:
                continue
            key = (page.page_id, target)
            if key in seen:
                continue
            seen.add(key)
            contradictions.append(
                ContextContradiction(
                    source_page_id=page.page_id,
                    target_page_id=target,
                    target_included=target in included_ids,
                )
            )
    return sorted(contradictions, key=lambda item: (item.source_page_id, item.target_page_id))


def _rank_key(page: ContextPage) -> tuple[float, float, str]:
    return (-page.confidence, -_freshness_epoch(page.freshness_ts), page.page_id)


def _freshness_epoch(value: str | None) -> float:
    if not value:
        return 0.0
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.timestamp()
    except ValueError:
        return 0.0


def _is_sensitive_pointer(pointer: str) -> bool:
    normalized = pointer.strip().lower()
    sensitive_prefixes = ("/secrets", "/auth", "/config", "/memory/private")
    sensitive_schemes = ("env:", "vault://", "secret://", "secrets://", "credential://")
    sensitive_markers = (
        "api_key",
        "apikey",
        "password",
        "passwd",
        "credential",
        "credentials",
        "bearer",
        "private_key",
        ".env",
        "/.ssh/",
        "id_rsa",
        "id_ed25519",
    )
    return (
        any(normalized == prefix or normalized.startswith(f"{prefix}/") for prefix in sensitive_prefixes)
        or normalized.startswith(sensitive_schemes)
        or any(marker in normalized for marker in sensitive_markers)
    )


def _normalize_non_empty_strings(value: list[str], *, label: str) -> list[str]:
    normalized: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"{label} must contain non-empty strings")
        stripped = item.strip()
        if stripped not in normalized:
            normalized.append(stripped)
    return sorted(normalized)


def _ensure_json_compatible(value: Any, *, label: str) -> None:
    try:
        json.loads(canonical_json(value))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} must be JSON-compatible") from exc


__all__ = [
    "ContextContradiction",
    "ContextPage",
    "ContextPageType",
    "ContextPack",
    "ContextPackExclusion",
    "ContextPackPage",
    "ContextProjectionRequest",
    "compile_context_pack",
    "compile_hivemind_review_context_pack",
    "context_compiler_json_schema",
    "context_pack_hash",
    "hivemind_review_packets_to_context_pages",
]
