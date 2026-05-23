from __future__ import annotations

import math
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .canonical import state_hash
from .schema_v0 import JsonPatchOp, PatchEnvelopeV0

HIVEMIND_CLAIMS_REGION = "/hivemind/claims"

_SLUG_PARTS_RE = re.compile(r"[^a-z0-9]+")
_SLUG_PATTERN = r"^[a-z0-9]+(?:-[a-z0-9]+)*$"

OntologyEntityType = Literal[
    "person",
    "organization",
    "org",
    "team",
    "role",
    "department",
    "client",
    "vendor",
    "stakeholder",
    "project",
    "product",
    "process",
    "workflow",
    "task",
    "decision",
    "document",
    "contract",
    "policy",
    "sop",
    "report",
    "ticket",
    "email_thread",
    "meeting_note",
    "system",
    "tool",
    "api",
    "repository",
    "database",
    "dataset",
    "table",
    "field",
    "metric",
    "dashboard",
    "risk",
    "control",
    "permission",
    "scope",
    "data_class",
    "compliance_requirement",
    "agent",
    "agent_bundle",
    "skill",
    "tool_scope",
    "eval_suite",
    "guardrail",
    "handoff_contract",
    "evidence",
    "claim",
    "source",
    "verification_result",
    "concept",
]
OntologyRelationType = Literal[
    "owns",
    "works_on",
    "works_in",
    "reports_to",
    "responsible_for",
    "depends_on",
    "blocks",
    "escalates_to",
    "approves",
    "governed_by",
    "references",
    "supersedes",
    "contradicts",
    "evidences",
    "derived_from",
    "feeds",
    "consumes",
    "produces",
    "transforms",
    "displayed_in",
    "has_access_to",
    "grants",
    "denies",
    "classified_as",
    "mitigated_by",
    "uses_tool",
    "uses_skill",
    "uses",
    "hands_off_to",
    "can_read",
    "can_propose",
    "can_verify",
    "merged_with",
    "proposed_for",
    "related_to",
]
OntologyEvidenceSourceType = Literal[
    "session",
    "document",
    "web",
    "repo",
    "journal",
    "operator",
    "tool_result",
    "system_event",
]
OntologyClaimStatus = Literal["proposed"]
ClaimVerificationStatus = Literal["needs_review", "supported", "contradicted", "rejected"]


def _normalize_slug(value: Any, *, field_name: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a string")
    raw = value.strip()
    if not raw:
        raise ValueError(f"{field_name} must be non-empty")
    if "/" in raw or "\\" in raw or ".." in raw or "~" in raw:
        raise ValueError(f"{field_name} must be a JSON-pointer-safe slug")
    slug = _SLUG_PARTS_RE.sub("-", raw.lower()).strip("-")
    if not slug:
        raise ValueError(f"{field_name} must contain an alphanumeric character")
    return slug


def _trim_non_empty(value: Any, *, field_name: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a string")
    trimmed = value.strip()
    if not trimmed:
        raise ValueError(f"{field_name} must be non-empty")
    return trimmed


def _normalize_slug_list(value: Any, *, field_name: str) -> list[str]:
    if not isinstance(value, list) or not value:
        raise ValueError(f"{field_name} must be a non-empty list")
    return [_normalize_slug(item, field_name=field_name) for item in value]


def _validate_confidence(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError("confidence must be a number between 0 and 1")
    if not 0 <= value <= 1:
        raise ValueError("confidence must be between 0 and 1")
    return float(value)


def _looks_like_source_envelope(value: Any) -> bool:
    if not isinstance(value, dict):
        return False
    keys = set(value)
    v0_envelope = "ops" in keys and bool(keys & {"source", "actor_id", "actor_type", "session_id", "run_id"})
    legacy_patch = {"source", "op", "path"}.issubset(keys) and value.get("op") in {"add", "replace", "remove", "test"}
    return v0_envelope or legacy_patch


def _validate_json_value(value: Any, *, field_name: str) -> Any:
    if _looks_like_source_envelope(value):
        raise ValueError(f"{field_name} must not retain raw source envelopes")
    if value is None or isinstance(value, str) or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"{field_name} must not contain non-finite floats")
        return value
    if isinstance(value, list):
        return [_validate_json_value(item, field_name=f"{field_name}[]") for item in value]
    if isinstance(value, dict):
        normalized: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str) or not key:
                raise ValueError(f"{field_name} must contain only non-empty string keys")
            normalized[key] = _validate_json_value(item, field_name=f"{field_name}.{key}")
        return normalized
    raise ValueError(f"{field_name} must be JSON-compatible")


def _validate_json_object(value: Any, *, field_name: str) -> dict[str, Any]:
    normalized = _validate_json_value(value, field_name=field_name)
    if not isinstance(normalized, dict):
        raise ValueError(f"{field_name} must be a JSON object")
    return normalized


class _OntologyModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class OntologyEntity(_OntologyModel):
    entity_id: str
    entity_type: OntologyEntityType
    name: str
    aliases: list[str] = Field(default_factory=list)
    properties: dict[str, Any] = Field(default_factory=dict)
    tags: list[str] = Field(default_factory=list)
    confidence: float = 1.0
    provenance: str
    created_ts: str
    updated_ts: str | None = None
    notes: str | None = None

    @field_validator("entity_id", mode="before")
    @classmethod
    def _validate_entity_id(cls, value: Any) -> str:
        return _normalize_slug(value, field_name="entity_id")

    @field_validator("name", "provenance", "created_ts", mode="before")
    @classmethod
    def _validate_required_text(cls, value: Any, info: Any) -> str:
        return _trim_non_empty(value, field_name=info.field_name)

    @field_validator("properties", mode="before")
    @classmethod
    def _validate_entity_properties(cls, value: Any) -> dict[str, Any]:
        return _validate_json_object(value, field_name="properties")

    @field_validator("confidence", mode="before")
    @classmethod
    def _validate_entity_confidence(cls, value: Any) -> float:
        return _validate_confidence(value)


class OntologyEvidence(_OntologyModel):
    evidence_id: str
    source_type: OntologyEvidenceSourceType
    source_ref: str
    summary: str
    collected_ts: str
    confidence: float = 1.0
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("evidence_id", mode="before")
    @classmethod
    def _validate_evidence_id(cls, value: Any) -> str:
        return _normalize_slug(value, field_name="evidence_id")

    @field_validator("source_ref", "summary", "collected_ts", mode="before")
    @classmethod
    def _validate_required_text(cls, value: Any, info: Any) -> str:
        return _trim_non_empty(value, field_name=info.field_name)

    @field_validator("metadata", mode="before")
    @classmethod
    def _validate_evidence_metadata(cls, value: Any) -> dict[str, Any]:
        return _validate_json_object(value, field_name="metadata")

    @field_validator("confidence", mode="before")
    @classmethod
    def _validate_evidence_confidence(cls, value: Any) -> float:
        return _validate_confidence(value)


class OntologyRelation(_OntologyModel):
    relation_id: str
    source_entity_id: str
    target_entity_id: str
    relation_type: OntologyRelationType
    evidence_refs: list[str] = Field(min_length=1)
    properties: dict[str, Any] = Field(default_factory=dict)
    confidence: float = 1.0
    provenance: str
    created_ts: str
    status: Literal["proposed"] = "proposed"

    @field_validator("relation_id", "source_entity_id", "target_entity_id", mode="before")
    @classmethod
    def _validate_ids(cls, value: Any, info: Any) -> str:
        return _normalize_slug(value, field_name=info.field_name)

    @field_validator("evidence_refs", mode="before")
    @classmethod
    def _validate_evidence_refs(cls, value: Any) -> list[str]:
        return _normalize_slug_list(value, field_name="evidence_refs")

    @field_validator("provenance", "created_ts", mode="before")
    @classmethod
    def _validate_required_text(cls, value: Any, info: Any) -> str:
        return _trim_non_empty(value, field_name=info.field_name)

    @field_validator("properties", mode="before")
    @classmethod
    def _validate_relation_properties(cls, value: Any) -> dict[str, Any]:
        return _validate_json_object(value, field_name="properties")

    @field_validator("confidence", mode="before")
    @classmethod
    def _validate_relation_confidence(cls, value: Any) -> float:
        return _validate_confidence(value)


class OntologyClaim(_OntologyModel):
    claim_id: str
    subject_entity_id: str
    predicate: str
    object_value: Any | None = None
    object_entity_id: str | None = None
    statement: str
    evidence_refs: list[str] = Field(min_length=1)
    provenance: str
    asserted_by: str
    created_ts: str
    confidence: float = 1.0
    status: OntologyClaimStatus = "proposed"
    freshness_ts: str | None = None
    scope: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("claim_id", "subject_entity_id", mode="before")
    @classmethod
    def _validate_claim_ids(cls, value: Any, info: Any) -> str:
        return _normalize_slug(value, field_name=info.field_name)

    @field_validator("object_entity_id", mode="before")
    @classmethod
    def _validate_optional_object_entity_id(cls, value: Any) -> str | None:
        if value is None:
            return None
        return _normalize_slug(value, field_name="object_entity_id")

    @field_validator("predicate", "statement", "provenance", "asserted_by", "created_ts", mode="before")
    @classmethod
    def _validate_required_text(cls, value: Any, info: Any) -> str:
        return _trim_non_empty(value, field_name=info.field_name)

    @field_validator("evidence_refs", mode="before")
    @classmethod
    def _validate_claim_evidence_refs(cls, value: Any) -> list[str]:
        return _normalize_slug_list(value, field_name="evidence_refs")

    @field_validator("object_value", mode="before")
    @classmethod
    def _validate_object_value(cls, value: Any) -> Any:
        return _validate_json_value(value, field_name="object_value")

    @field_validator("metadata", mode="before")
    @classmethod
    def _validate_metadata(cls, value: Any) -> dict[str, Any]:
        return _validate_json_object(value, field_name="metadata")

    @field_validator("confidence", mode="before")
    @classmethod
    def _validate_claim_confidence(cls, value: Any) -> float:
        return _validate_confidence(value)

    @model_validator(mode="after")
    def _validate_claim_semantics(self) -> "OntologyClaim":
        if self.status != "proposed":
            raise ValueError("OntologyClaim status must remain proposed")
        if self.object_entity_id is None and self.object_value is None:
            raise ValueError("OntologyClaim requires object_value or object_entity_id")
        return self


class ClaimVerification(_OntologyModel):
    verification_id: str
    claim_id: str
    reviewer_id: str
    status: ClaimVerificationStatus
    reviewed_ts: str
    evidence_checked: list[str] = Field(min_length=1)
    notes: str | None = None
    canonical_fact: bool = False

    @field_validator("verification_id", "claim_id", "reviewer_id", mode="before")
    @classmethod
    def _validate_ids(cls, value: Any, info: Any) -> str:
        return _normalize_slug(value, field_name=info.field_name)

    @field_validator("reviewed_ts", mode="before")
    @classmethod
    def _validate_reviewed_ts(cls, value: Any) -> str:
        return _trim_non_empty(value, field_name="reviewed_ts")

    @field_validator("evidence_checked", mode="before")
    @classmethod
    def _validate_evidence_checked(cls, value: Any) -> list[str]:
        return _normalize_slug_list(value, field_name="evidence_checked")

    @model_validator(mode="after")
    def _validate_no_canonical_promotion(self) -> "ClaimVerification":
        if self.canonical_fact is not False:
            raise ValueError("ClaimVerification cannot promote canonical facts in v0")
        return self


def _validated_claim(claim: OntologyClaim | dict[str, Any]) -> OntologyClaim:
    payload = claim.model_dump(mode="python", warnings=False) if isinstance(claim, OntologyClaim) else claim
    return OntologyClaim.model_validate(payload)


def _claim_for_hash(claim: OntologyClaim | dict[str, Any]) -> dict[str, Any]:
    normalized = _validated_claim(claim)
    payload = normalized.model_dump(mode="json")
    payload["evidence_refs"] = sorted(payload["evidence_refs"])
    return payload


def ontology_claim_hash(claim: OntologyClaim | dict[str, Any]) -> str:
    return state_hash(_claim_for_hash(claim))


def ontology_claim_to_patch(
    claim: OntologyClaim | dict[str, Any],
    *,
    ts: str = "1970-01-01T00:00:00Z",
    actor_id: str = "hivemind",
    session_id: str | None = None,
    run_id: str | None = None,
) -> PatchEnvelopeV0:
    normalized = _validated_claim(claim)
    return PatchEnvelopeV0(
        id=f"hivemind-claim-{normalized.claim_id}",
        ts=ts,
        session_id=session_id,
        run_id=run_id,
        actor_id=actor_id,
        actor_type="system",
        source="patch_loop.ontology",
        ops=[
            JsonPatchOp(
                op="add",
                path=f"{HIVEMIND_CLAIMS_REGION}/{normalized.claim_id}",
                value=normalized.model_dump(mode="json", exclude_none=True),
            )
        ],
        provenance={
            "hivemind_claim_proposal_only": True,
            "requires_claim_verification": True,
            "no_canonical_fact_promotion": True,
            "no_journal_append": True,
            "no_runtime_switch": True,
            "no_live_execution": True,
            "no_" + "service_" + "restart": True,
            "claim_hash": ontology_claim_hash(normalized),
        },
        visibility="internal",
        sensitivity="low",
        confidence=normalized.confidence,
    )


def _schema_require_status_const(schema: dict[str, Any]) -> dict[str, Any]:
    required = schema.setdefault("required", [])
    if "status" not in required:
        required.append("status")
    schema.setdefault("properties", {}).setdefault("status", {})["const"] = "proposed"
    return schema


def _schema_slug_property(schema: dict[str, Any], field_name: str) -> None:
    prop = schema.setdefault("properties", {}).setdefault(field_name, {})
    prop["type"] = "string"
    prop["minLength"] = 1
    prop["pattern"] = _SLUG_PATTERN


def _schema_optional_slug_property(schema: dict[str, Any], field_name: str) -> None:
    prop = schema.setdefault("properties", {}).setdefault(field_name, {})
    prop.pop("type", None)
    prop.pop("minLength", None)
    prop.pop("pattern", None)
    prop["anyOf"] = [
        {"type": "string", "minLength": 1, "pattern": _SLUG_PATTERN},
        {"type": "null"},
    ]
    prop.setdefault("default", None)


def _schema_text_property(schema: dict[str, Any], field_name: str) -> None:
    prop = schema.setdefault("properties", {}).setdefault(field_name, {})
    prop["type"] = "string"
    prop["minLength"] = 1


def _schema_confidence_property(schema: dict[str, Any]) -> None:
    prop = schema.setdefault("properties", {}).setdefault("confidence", {})
    prop["minimum"] = 0
    prop["maximum"] = 1


def _schema_evidence_refs(schema: dict[str, Any], field_name: str = "evidence_refs") -> None:
    prop = schema.setdefault("properties", {}).setdefault(field_name, {})
    prop["type"] = "array"
    prop["minItems"] = 1
    prop["items"] = {"type": "string", "minLength": 1, "pattern": _SLUG_PATTERN}


def ontology_entity_json_schema() -> dict[str, Any]:
    schema = OntologyEntity.model_json_schema()
    _schema_slug_property(schema, "entity_id")
    for field_name in ("name", "provenance", "created_ts"):
        _schema_text_property(schema, field_name)
    _schema_confidence_property(schema)
    return schema


def ontology_relation_json_schema() -> dict[str, Any]:
    schema = _schema_require_status_const(OntologyRelation.model_json_schema())
    for field_name in ("relation_id", "source_entity_id", "target_entity_id"):
        _schema_slug_property(schema, field_name)
    for field_name in ("provenance", "created_ts"):
        _schema_text_property(schema, field_name)
    _schema_evidence_refs(schema)
    _schema_confidence_property(schema)
    return schema


def ontology_evidence_json_schema() -> dict[str, Any]:
    schema = OntologyEvidence.model_json_schema()
    _schema_slug_property(schema, "evidence_id")
    for field_name in ("source_ref", "summary", "collected_ts"):
        _schema_text_property(schema, field_name)
    _schema_confidence_property(schema)
    return schema


def ontology_claim_json_schema() -> dict[str, Any]:
    schema = _schema_require_status_const(OntologyClaim.model_json_schema())
    for field_name in ("claim_id", "subject_entity_id"):
        _schema_slug_property(schema, field_name)
    _schema_optional_slug_property(schema, "object_entity_id")
    for field_name in ("predicate", "statement", "provenance", "asserted_by", "created_ts"):
        _schema_text_property(schema, field_name)
    _schema_evidence_refs(schema)
    _schema_confidence_property(schema)
    schema["anyOf"] = [
        {"required": ["object_value"], "properties": {"object_value": {"not": {"type": "null"}}}},
        {"required": ["object_entity_id"], "properties": {"object_entity_id": {"type": "string", "pattern": _SLUG_PATTERN}}},
    ]
    return schema


def claim_verification_json_schema() -> dict[str, Any]:
    schema = ClaimVerification.model_json_schema()
    for field_name in ("verification_id", "claim_id", "reviewer_id"):
        _schema_slug_property(schema, field_name)
    _schema_text_property(schema, "reviewed_ts")
    _schema_evidence_refs(schema, "evidence_checked")
    required = schema.setdefault("required", [])
    if "canonical_fact" not in required:
        required.append("canonical_fact")
    schema.setdefault("properties", {}).setdefault("canonical_fact", {})["const"] = False
    return schema


def ontology_json_schema() -> dict[str, Any]:
    defs = {
        "entity": ontology_entity_json_schema(),
        "relation": ontology_relation_json_schema(),
        "evidence": ontology_evidence_json_schema(),
        "claim": ontology_claim_json_schema(),
        "verification": claim_verification_json_schema(),
    }
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {name: {"$ref": f"#/$defs/{name}"} for name in defs},
        "$defs": defs,
    }


__all__ = [
    "HIVEMIND_CLAIMS_REGION",
    "ClaimVerification",
    "OntologyClaim",
    "OntologyEntity",
    "OntologyEvidence",
    "OntologyRelation",
    "claim_verification_json_schema",
    "ontology_claim_hash",
    "ontology_claim_json_schema",
    "ontology_claim_to_patch",
    "ontology_entity_json_schema",
    "ontology_evidence_json_schema",
    "ontology_json_schema",
    "ontology_relation_json_schema",
]
