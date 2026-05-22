from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .ontology import HIVEMIND_CLAIMS_REGION, OntologyClaim
from .primary_state_store import load_primary_state

_SLUG_PARTS_RE = re.compile(r"[^a-z0-9]+")
_SECRET_MARKERS = (
    "token",
    "secret",
    "password",
    "passwd",
    "api_key",
    "apikey",
    "authorization",
    "bearer",
    "credential",
)
_SAFETY_FLAGS = (
    "explicit_journal_path_required",
    "read_only_projection",
    "proposal_only",
    "no_canonical_fact_promotion",
    "raw_payload_omitted",
    "no_default_patch_log_write",
    "no_runtime_switch",
    "no_live_execution",
    "no_service_restart",
)


def _normalize_slug(value: str | None) -> str | None:
    if value is None:
        return None
    raw = value.strip()
    if not raw:
        return None
    slug = _SLUG_PARTS_RE.sub("-", raw.lower()).strip("-")
    return slug or None


def _normalize_filter_slug(value: str | None, *, blocker_name: str) -> tuple[str | None, str | None]:
    if value is None:
        return None, None
    if not isinstance(value, str):
        return None, blocker_name
    raw = value.strip()
    if not raw:
        return None, blocker_name
    if "/" in raw or "\\" in raw or "." in raw or "~" in raw:
        return None, blocker_name
    slug = _normalize_slug(raw)
    if slug is None:
        return None, blocker_name
    return slug, None


def _normalize_text_filter(value: str | None, *, blocker_name: str) -> tuple[str | None, str | None]:
    if value is None:
        return None, None
    if not isinstance(value, str):
        return None, blocker_name
    raw = value.strip()
    if not raw:
        return None, blocker_name
    return raw, None


def _looks_like_source_envelope(value: Any) -> bool:
    if isinstance(value, list):
        return any(_looks_like_source_envelope(item) for item in value)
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
    return any(_looks_like_source_envelope(child) for child in value.values())


def _safe_text(value: Any, *, fallback: str = "unknown") -> str:
    if not isinstance(value, str) or not value.strip():
        return fallback
    text = value.strip()
    lowered = text.lower()
    marker_scan = lowered.replace("-", "_").replace(" ", "_")
    if any(marker in lowered or marker in marker_scan for marker in _SECRET_MARKERS):
        return "[REDACTED]"
    if text.startswith("{") or text.startswith("["):
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            parsed = None
        if _looks_like_source_envelope(parsed):
            return "[REDACTED]"
    if len(text) > 160:
        return f"{text[:157]}..."
    return text


def _claim_query_blob(claim: OntologyClaim) -> str:
    payload = claim.model_dump(mode="json")
    return json.dumps(payload, sort_keys=True, ensure_ascii=False).lower()


class HiveMindClaimSummary(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    claim_id: str
    path: str
    status: str
    subject_entity_id: str
    predicate: str
    evidence_count: int = Field(ge=0)
    confidence: float = Field(ge=0, le=1)
    source: str
    freshness: str
    raw_payload_omitted: bool = True

    @model_validator(mode="after")
    def _validate_summary(self) -> "HiveMindClaimSummary":
        if not self.claim_id:
            raise ValueError("claim_id must be non-empty")
        if not self.path.startswith(f"{HIVEMIND_CLAIMS_REGION}/"):
            raise ValueError("path must be under /hivemind/claims")
        if not self.status:
            raise ValueError("status must be non-empty")
        if not self.subject_entity_id:
            raise ValueError("subject_entity_id must be non-empty")
        if not self.predicate:
            raise ValueError("predicate must be non-empty")
        if not self.source:
            raise ValueError("source must be non-empty")
        if not self.freshness:
            raise ValueError("freshness must be non-empty")
        if self.raw_payload_omitted is not True:
            raise ValueError("raw_payload_omitted must be true")
        return self


class HiveMindClaimQueryReport(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    status: str
    journal_path: str
    journal_exists: bool
    journal_count: int | None = None
    journal_hash: str | None = None
    state_hash: str | None = None
    claim_count: int = 0
    invalid_claim_count: int = 0
    claims: list[HiveMindClaimSummary] = Field(default_factory=list)
    filters: dict[str, str] = Field(default_factory=dict)
    blockers: list[str] = Field(default_factory=list)
    explicit_journal_path_required: bool = True
    read_only_projection: bool = True
    proposal_only: bool = True
    no_canonical_fact_promotion: bool = True
    raw_payload_omitted: bool = True
    no_default_patch_log_write: bool = True
    no_runtime_switch: bool = True
    no_live_execution: bool = True
    no_service_restart: bool = True

    @model_validator(mode="after")
    def _validate_report(self) -> "HiveMindClaimQueryReport":
        if not self.status:
            raise ValueError("status must be non-empty")
        if self.claim_count != len(self.claims):
            raise ValueError("claim_count must match claims length")
        if self.invalid_claim_count < 0:
            raise ValueError("invalid_claim_count must be non-negative")
        if not all(
            (
                self.explicit_journal_path_required,
                self.read_only_projection,
                self.proposal_only,
                self.no_canonical_fact_promotion,
                self.raw_payload_omitted,
                self.no_default_patch_log_write,
                self.no_runtime_switch,
                self.no_live_execution,
                self.no_service_restart,
            )
        ):
            raise ValueError("Hive-Mind claim query safety flags must be true")
        return self


def _claim_matches(
    claim: OntologyClaim,
    *,
    claim_id: str | None,
    subject_entity_id: str | None,
    predicate: str | None,
    query: str | None,
) -> bool:
    if claim_id is not None and claim.claim_id != claim_id:
        return False
    if subject_entity_id is not None and claim.subject_entity_id != subject_entity_id:
        return False
    if predicate is not None and claim.predicate != predicate:
        return False
    if query is not None and query.lower() not in _claim_query_blob(claim):
        return False
    return True


def _summary_for_claim(claim: OntologyClaim) -> HiveMindClaimSummary:
    safe_claim_id = _safe_text(claim.claim_id)
    return HiveMindClaimSummary(
        claim_id=safe_claim_id,
        path=f"{HIVEMIND_CLAIMS_REGION}/{safe_claim_id}",
        status=claim.status,
        subject_entity_id=_safe_text(claim.subject_entity_id),
        predicate=_safe_text(claim.predicate),
        evidence_count=len(claim.evidence_refs),
        confidence=claim.confidence,
        source=_safe_text(claim.provenance),
        freshness=_safe_text(claim.freshness_ts or claim.created_ts),
    )


def _summaries_from_claims(
    raw_claims: dict[str, Any],
    claim_order: list[str],
    *,
    claim_id: str | None,
    subject_entity_id: str | None,
    predicate: str | None,
    query: str | None,
) -> tuple[list[HiveMindClaimSummary], int]:
    ordered_keys = [key for key in claim_order if key in raw_claims]
    ordered_key_set = set(ordered_keys)
    keys = ordered_keys + sorted(key for key in raw_claims if key not in ordered_key_set)
    summaries: list[HiveMindClaimSummary] = []
    invalid_count = 0
    for key in keys:
        try:
            claim = OntologyClaim.model_validate(raw_claims[key])
        except (TypeError, ValueError):
            invalid_count += 1
            continue
        if key != claim.claim_id:
            invalid_count += 1
            continue
        if not _claim_matches(
            claim,
            claim_id=claim_id,
            subject_entity_id=subject_entity_id,
            predicate=predicate,
            query=query,
        ):
            continue
        summaries += [_summary_for_claim(claim)]
    return summaries, invalid_count


def summarize_hivemind_claims(
    journal_path: str | Path,
    *,
    claim_id: str | None = None,
    subject_entity_id: str | None = None,
    predicate: str | None = None,
    query: str | None = None,
) -> HiveMindClaimQueryReport:
    journal = Path(journal_path).expanduser()
    normalized_claim_id, claim_filter_blocker = _normalize_filter_slug(
        claim_id,
        blocker_name="invalid_claim_id_filter",
    )
    normalized_subject, subject_filter_blocker = _normalize_filter_slug(
        subject_entity_id,
        blocker_name="invalid_subject_entity_id_filter",
    )
    normalized_predicate, predicate_filter_blocker = _normalize_text_filter(
        predicate,
        blocker_name="invalid_predicate_filter",
    )
    normalized_query, query_filter_blocker = _normalize_text_filter(
        query,
        blocker_name="invalid_query_filter",
    )
    filters = {
        key: value
        for key, value in {
            "claim_id": _safe_text(normalized_claim_id, fallback="") if normalized_claim_id else None,
            "subject_entity_id": _safe_text(normalized_subject, fallback="") if normalized_subject else None,
            "predicate": _safe_text(normalized_predicate, fallback="") if normalized_predicate else None,
            "query": _safe_text(normalized_query, fallback="") if normalized_query else None,
        }.items()
        if value
    }
    filter_blockers = [
        blocker
        for blocker in (claim_filter_blocker, subject_filter_blocker, predicate_filter_blocker, query_filter_blocker)
        if blocker
    ]
    if filter_blockers:
        return HiveMindClaimQueryReport(
            status="blocked",
            journal_path=str(journal),
            journal_exists=journal.exists(),
            filters=filters,
            blockers=filter_blockers,
        )
    try:
        snapshot = load_primary_state(journal)
    except Exception as exc:
        return HiveMindClaimQueryReport(
            status="blocked",
            journal_path=str(journal),
            journal_exists=journal.exists(),
            filters=filters,
            blockers=[f"{type(exc).__name__}: primary state unavailable"],
        )

    summaries, invalid_count = _summaries_from_claims(
        snapshot.state.hivemind.claims,
        snapshot.state.hivemind.claim_order,
        claim_id=normalized_claim_id,
        subject_entity_id=normalized_subject,
        predicate=normalized_predicate,
        query=normalized_query,
    )
    return HiveMindClaimQueryReport(
        status="ready",
        journal_path=str(journal),
        journal_exists=journal.exists(),
        journal_count=snapshot.envelope_count,
        journal_hash=snapshot.journal_hash,
        state_hash=snapshot.state_hash,
        claim_count=len(summaries),
        invalid_claim_count=invalid_count,
        claims=summaries,
        filters=filters,
    )


def query_hivemind_claims(
    journal_path: str | Path,
    *,
    claim_id: str | None = None,
    subject_entity_id: str | None = None,
    predicate: str | None = None,
    query: str | None = None,
) -> HiveMindClaimQueryReport:
    """Return read-only safe Hive-Mind claim query results from an explicit primary journal."""
    return summarize_hivemind_claims(
        journal_path,
        claim_id=claim_id,
        subject_entity_id=subject_entity_id,
        predicate=predicate,
        query=query,
    )


def hivemind_claim_summary_json_schema() -> dict[str, Any]:
    schema = HiveMindClaimSummary.model_json_schema(mode="serialization")
    properties = schema.setdefault("properties", {})
    properties["raw_payload_omitted"] = {"const": True, "default": True, "title": "Raw Payload Omitted"}
    required = list(schema.get("required", []))
    if "raw_payload_omitted" not in required:
        required += ["raw_payload_omitted"]
    schema["required"] = required
    return schema


def _report_json_schema() -> dict[str, Any]:
    schema = HiveMindClaimQueryReport.model_json_schema(mode="serialization")
    properties = schema.setdefault("properties", {})
    required = list(schema.get("required", []))
    for flag in _SAFETY_FLAGS:
        properties[flag] = {"const": True, "default": True, "title": flag.replace("_", " ").title()}
        if flag not in required:
            required += [flag]
    summary_def = schema.setdefault("$defs", {}).setdefault("HiveMindClaimSummary", {})
    summary_properties = summary_def.setdefault("properties", {})
    summary_properties["raw_payload_omitted"] = {
        "const": True,
        "default": True,
        "title": "Raw Payload Omitted",
    }
    summary_required = list(summary_def.get("required", []))
    if "raw_payload_omitted" not in summary_required:
        summary_required += ["raw_payload_omitted"]
    summary_def["required"] = summary_required
    schema["required"] = required
    return schema


def hivemind_claim_query_json_schema() -> dict[str, Any]:
    return {
        "title": "HiveMindClaimQuery",
        "type": "object",
        "description": "Read-only safe summaries for /hivemind/claims from an explicit primary journal.",
        "properties": {
            "summary": hivemind_claim_summary_json_schema(),
            "report": _report_json_schema(),
        },
        "additionalProperties": False,
    }


__all__ = [
    "HiveMindClaimSummary",
    "HiveMindClaimQueryReport",
    "hivemind_claim_query_json_schema",
    "hivemind_claim_summary_json_schema",
    "query_hivemind_claims",
    "summarize_hivemind_claims",
]
