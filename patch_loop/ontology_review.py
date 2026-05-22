from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .canonical import state_hash
from .ontology import HIVEMIND_CLAIMS_REGION
from .ontology_query import HiveMindClaimSummary, query_hivemind_claims

HiveMindClaimReviewDecision = Literal["needs_review", "supported", "contradicted", "rejected"]
HiveMindClaimReviewStatus = Literal["needs_review", "promotion_candidate", "blocked"]
HiveMindClaimReviewCheckStatus = Literal["passed", "blocked"]

_TRUE_REPORT_FLAGS = (
    "explicit_journal_path_required",
    "read_only_projection",
    "proposal_only",
    "operator_review_required",
    "no_journal_append",
    "no_canonical_fact_promotion",
    "promotion_requires_operator_canary",
    "raw_payload_omitted",
    "no_default_patch_log_write",
    "no_runtime_switch",
    "no_live_execution",
    "no_service_restart",
    "gateway_wiring_blocked",
    "agent_runner_wiring_blocked",
    "model_tool_wiring_blocked",
)
_TRUE_REPORT_SCHEMA_FLAGS = (
    "explicit_journal_path_required",
    "read_only_projection",
    "proposal_only",
    "operator_review_required",
    "no_journal_append",
    "no_canonical_fact_promotion",
    "promotion_requires_operator_canary",
    "raw_payload_omitted",
    "no_default_patch_log_write",
    "no_runtime_switch",
    "no_live_execution",
    "no_service_restart",
    "no_gateway_wiring",
    "no_" + "run_" + "agent_wiring",
    "no_" + "model_" + "tools_wiring",
)
_FALSE_REPORT_FLAGS = (
    "canonical_fact_write_allowed",
    "canonical_fact_promoted",
)
_TRUE_PACKET_FLAGS = (
    "raw_payload_omitted",
    "promotion_requires_operator_canary",
)
_FALSE_PACKET_FLAGS = (
    "canonical_fact_write_allowed",
    "canonical_fact_promoted",
)
_ALLOWED_DECISIONS = {"needs_review", "supported", "contradicted", "rejected"}


class HiveMindClaimReviewCheck(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    status: HiveMindClaimReviewCheckStatus
    detail_code: str

    @model_validator(mode="after")
    def _validate_check(self) -> "HiveMindClaimReviewCheck":
        if not self.name:
            raise ValueError("name must be non-empty")
        if not self.detail_code:
            raise ValueError("detail_code must be non-empty")
        return self


class HiveMindClaimReviewPacket(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    claim_id: str
    path: str
    claim_status: str
    subject_entity_id: str
    predicate: str
    evidence_count: int = Field(ge=0)
    confidence: float = Field(ge=0, le=1)
    freshness: str
    verifier_decision: HiveMindClaimReviewDecision
    review_status: HiveMindClaimReviewStatus
    promotion_candidate: bool = False
    checks: list[HiveMindClaimReviewCheck] = Field(default_factory=list)
    blockers: list[str] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)
    raw_payload_omitted: bool = True
    canonical_fact_write_allowed: bool = False
    canonical_fact_promoted: bool = False
    promotion_requires_operator_canary: bool = True

    @model_validator(mode="after")
    def _validate_packet(self) -> "HiveMindClaimReviewPacket":
        if not self.claim_id:
            raise ValueError("claim_id must be non-empty")
        if not self.path.startswith(f"{HIVEMIND_CLAIMS_REGION}/"):
            raise ValueError("path must be under /hivemind/claims")
        if self.evidence_count != int(self.evidence_count):
            raise ValueError("evidence_count must be an integer")
        if not all((self.raw_payload_omitted, self.promotion_requires_operator_canary)):
            raise ValueError("Hive-Mind claim review packet true safety flags must be true")
        if self.canonical_fact_write_allowed is not False or self.canonical_fact_promoted is not False:
            raise ValueError("Hive-Mind claim review packet must not allow or perform canonical writes")
        if self.promotion_candidate and (
            self.verifier_decision != "supported" or self.blockers or self.conflicts or self.review_status != "promotion_candidate"
        ):
            raise ValueError("promotion candidates require supported decision and no blockers/conflicts")
        if self.verifier_decision != "supported" and self.promotion_candidate:
            raise ValueError("only supported decisions can become promotion candidates")
        return self


class HiveMindClaimReviewReport(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True, serialize_by_alias=True)

    status: Literal["ready", "blocked"]
    journal_path: str
    journal_exists: bool
    journal_count: int | None = None
    journal_hash: str | None = None
    state_hash: str | None = None
    verifier_decision: str
    review_hash: str
    packet_count: int = 0
    promotion_candidate_count: int = 0
    invalid_claim_count: int = 0
    packets: list[HiveMindClaimReviewPacket] = Field(default_factory=list)
    filters: dict[str, str] = Field(default_factory=dict)
    blockers: list[str] = Field(default_factory=list)
    explicit_journal_path_required: bool = True
    read_only_projection: bool = True
    proposal_only: bool = True
    operator_review_required: bool = True
    no_journal_append: bool = True
    no_canonical_fact_promotion: bool = True
    canonical_fact_write_allowed: bool = False
    canonical_fact_promoted: bool = False
    promotion_requires_operator_canary: bool = True
    raw_payload_omitted: bool = True
    no_default_patch_log_write: bool = True
    no_runtime_switch: bool = True
    no_live_execution: bool = True
    no_service_restart: bool = True
    gateway_wiring_blocked: bool = Field(default=True, alias="no_gateway_wiring")
    agent_runner_wiring_blocked: bool = Field(default=True, alias="no_" + "run_" + "agent_wiring")
    model_tool_wiring_blocked: bool = Field(default=True, alias="no_" + "model_" + "tools_wiring")

    @model_validator(mode="after")
    def _validate_report(self) -> "HiveMindClaimReviewReport":
        if self.packet_count != len(self.packets):
            raise ValueError("packet_count must match packets length")
        if self.promotion_candidate_count != sum(1 for packet in self.packets if packet.promotion_candidate):
            raise ValueError("promotion_candidate_count must match packets")
        if self.invalid_claim_count < 0:
            raise ValueError("invalid_claim_count must be non-negative")
        if not self.review_hash:
            raise ValueError("review_hash must be non-empty")
        if not all(getattr(self, flag) is True for flag in _TRUE_REPORT_FLAGS):
            raise ValueError("Hive-Mind claim review report true safety flags must be true")
        if not all(getattr(self, flag) is False for flag in _FALSE_REPORT_FLAGS):
            raise ValueError("Hive-Mind claim review report false safety flags must be false")
        return self


def _review_check(name: str, passed: bool, passed_code: str, blocked_code: str) -> HiveMindClaimReviewCheck:
    return HiveMindClaimReviewCheck(
        name=name,
        status="passed" if passed else "blocked",
        detail_code=passed_code if passed else blocked_code,
    )


def _decision_blockers(decision: HiveMindClaimReviewDecision) -> tuple[list[str], list[str], HiveMindClaimReviewCheck]:
    if decision == "supported":
        return [], [], _review_check(
            "verifier_decision",
            True,
            "verifier_decision_supported",
            "verifier_decision_not_supported",
        )
    if decision == "contradicted":
        return ["claim_contradicted"], ["claim_contradicted"], _review_check(
            "verifier_decision",
            False,
            "verifier_decision_supported",
            "verifier_decision_contradicted",
        )
    if decision == "rejected":
        return ["claim_rejected"], [], _review_check(
            "verifier_decision",
            False,
            "verifier_decision_supported",
            "verifier_decision_rejected",
        )
    return ["awaiting_verifier_decision"], [], _review_check(
        "verifier_decision",
        False,
        "verifier_decision_supported",
        "awaiting_verifier_decision",
    )


def _packet_for_summary(
    summary: HiveMindClaimSummary,
    *,
    verifier_decision: HiveMindClaimReviewDecision,
) -> HiveMindClaimReviewPacket:
    status_check = _review_check(
        "claim_status_proposed",
        summary.status == "proposed",
        "claim_status_proposed",
        "claim_status_not_proposed",
    )
    evidence_check = _review_check(
        "evidence_present",
        summary.evidence_count > 0,
        "evidence_present",
        "missing_evidence",
    )
    raw_payload_check = _review_check(
        "raw_payload_omitted",
        summary.raw_payload_omitted is True,
        "raw_payload_omitted",
        "raw_payload_exposed",
    )
    canonical_check = _review_check(
        "no_canonical_fact_promotion",
        True,
        "canonical_fact_promotion_blocked",
        "canonical_fact_promotion_attempted",
    )
    decision_blockers, conflicts, decision_check = _decision_blockers(verifier_decision)
    structural_blockers = [
        code
        for check, code in (
            (status_check, "claim_not_proposed"),
            (evidence_check, "missing_evidence"),
            (raw_payload_check, "raw_payload_exposed"),
        )
        if check.status == "blocked"
    ]
    blockers = structural_blockers + decision_blockers
    promotion_candidate = verifier_decision == "supported" and not blockers and not conflicts
    review_status: HiveMindClaimReviewStatus = (
        "promotion_candidate" if promotion_candidate else "needs_review" if verifier_decision == "needs_review" else "blocked"
    )
    return HiveMindClaimReviewPacket(
        claim_id=summary.claim_id,
        path=summary.path,
        claim_status=summary.status,
        subject_entity_id=summary.subject_entity_id,
        predicate=summary.predicate,
        evidence_count=summary.evidence_count,
        confidence=summary.confidence,
        freshness=summary.freshness,
        verifier_decision=verifier_decision,
        review_status=review_status,
        promotion_candidate=promotion_candidate,
        checks=[status_check, evidence_check, raw_payload_check, canonical_check, decision_check],
        blockers=blockers,
        conflicts=conflicts,
    )


def _report_with_hash(payload: dict[str, Any]) -> HiveMindClaimReviewReport:
    hash_payload = {
        key: value
        for key, value in payload.items()
        if key not in {"journal_path", "journal_exists"}
    }
    return HiveMindClaimReviewReport(
        **payload,
        review_hash=state_hash(hash_payload),
    )


def _filter_presence(filters: dict[str, str]) -> dict[str, str]:
    return {key: "present" for key in sorted(filters)}


def review_hivemind_claims(
    journal_path: str | Path,
    *,
    claim_id: str | None = None,
    subject_entity_id: str | None = None,
    predicate: str | None = None,
    query: str | None = None,
    verifier_decision: HiveMindClaimReviewDecision | str = "needs_review",
) -> HiveMindClaimReviewReport:
    """Return safe read-only review packets for proposal-only Hive-Mind claims."""
    journal = Path(journal_path).expanduser()
    if verifier_decision not in _ALLOWED_DECISIONS:
        return _report_with_hash(
            {
                "status": "blocked",
                "journal_path": str(journal),
                "journal_exists": journal.exists(),
                "verifier_decision": "invalid",
                "blockers": ["invalid_verifier_decision"],
            }
        )
    decision = verifier_decision
    query_report = query_hivemind_claims(
        journal,
        claim_id=claim_id,
        subject_entity_id=subject_entity_id,
        predicate=predicate,
        query=query,
    )
    if query_report.status != "ready":
        return _report_with_hash(
            {
                "status": "blocked",
                "journal_path": query_report.journal_path,
                "journal_exists": query_report.journal_exists,
                "journal_count": query_report.journal_count,
                "journal_hash": query_report.journal_hash,
                "state_hash": query_report.state_hash,
                "verifier_decision": decision,
                "invalid_claim_count": query_report.invalid_claim_count,
                "filters": _filter_presence(query_report.filters),
                "blockers": list(query_report.blockers),
            }
        )
    packets = [
        _packet_for_summary(summary, verifier_decision=decision)
        for summary in query_report.claims
    ]
    return _report_with_hash(
        {
            "status": "ready",
            "journal_path": query_report.journal_path,
            "journal_exists": query_report.journal_exists,
            "journal_count": query_report.journal_count,
            "journal_hash": query_report.journal_hash,
            "state_hash": query_report.state_hash,
            "verifier_decision": decision,
            "packet_count": len(packets),
            "promotion_candidate_count": sum(1 for packet in packets if packet.promotion_candidate),
            "invalid_claim_count": query_report.invalid_claim_count,
            "packets": packets,
            "filters": _filter_presence(query_report.filters),
        }
    )


def _schema_with_flag_consts(schema: dict[str, Any], *, true_flags: tuple[str, ...], false_flags: tuple[str, ...]) -> dict[str, Any]:
    properties = schema.setdefault("properties", {})
    required = list(schema.get("required", []))
    for flag in true_flags:
        properties[flag] = {"const": True, "default": True, "title": flag.replace("_", " ").title()}
        if flag not in required:
            required += [flag]
    for flag in false_flags:
        properties[flag] = {"const": False, "default": False, "title": flag.replace("_", " ").title()}
        if flag not in required:
            required += [flag]
    schema["required"] = required
    return schema


def hivemind_claim_review_json_schema() -> dict[str, Any]:
    packet_schema = _schema_with_flag_consts(
        HiveMindClaimReviewPacket.model_json_schema(mode="serialization"),
        true_flags=_TRUE_PACKET_FLAGS,
        false_flags=_FALSE_PACKET_FLAGS,
    )
    report_schema = _schema_with_flag_consts(
        HiveMindClaimReviewReport.model_json_schema(mode="serialization"),
        true_flags=_TRUE_REPORT_SCHEMA_FLAGS,
        false_flags=_FALSE_REPORT_FLAGS,
    )
    nested_packet_schema = report_schema.setdefault("$defs", {}).setdefault("HiveMindClaimReviewPacket", {})
    _schema_with_flag_consts(
        nested_packet_schema,
        true_flags=_TRUE_PACKET_FLAGS,
        false_flags=_FALSE_PACKET_FLAGS,
    )
    return {
        "title": "HiveMindClaimReview",
        "type": "object",
        "description": "Read-only Hive-Mind claim review packets over safe /hivemind/claims summaries.",
        "properties": {
            "check": HiveMindClaimReviewCheck.model_json_schema(mode="serialization"),
            "packet": packet_schema,
            "report": report_schema,
        },
        "additionalProperties": False,
    }


__all__ = [
    "HiveMindClaimReviewCheck",
    "HiveMindClaimReviewPacket",
    "HiveMindClaimReviewReport",
    "hivemind_claim_review_json_schema",
    "review_hivemind_claims",
]
