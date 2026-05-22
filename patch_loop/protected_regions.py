from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter


class ProtectedRegionStatus(StrEnum):
    allowed = "allowed"
    blocked = "blocked"
    invalid = "invalid"
    requires_scope = "requires_scope"


class ProtectedRegionKind(StrEnum):
    protected = "protected"
    proposal = "proposal"


class ProtectedRegionRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rule_id: str
    prefix: str
    kind: ProtectedRegionKind
    description: str
    allowed_proposal_operations: list[str] = Field(default_factory=list)


class ProtectedRegionDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    normalized_path: str | None
    operation: str
    normalized_operation: str
    allowed: bool
    status: ProtectedRegionStatus
    matched_rule: str | None = None
    matched_prefix: str | None = None
    reason: str
    blockers: list[str] = Field(default_factory=list)
    metadata: dict[str, bool] = Field(default_factory=dict)


_SAFETY_METADATA = {
    "protected_region_registry_only": True,
    "no_runtime_switch": True,
    "no_live_execution": True,
    "no_default_patch_log_write": True,
    "no_state_mutation": True,
}

_MUTATION_OPERATIONS = frozenset(
    {
        "add",
        "replace",
        "remove",
        "move",
        "copy",
        "write",
        "delete",
        "update",
        "patch",
    }
)
_READ_OPERATIONS = frozenset({"read", "test", "inspect"})
_PROPOSE_OPERATIONS = frozenset({"propose", "propose_add", "propose_replace", "propose_remove", "proposed_write"})

_PROTECTED_PREFIXES = (
    "/event_log/metadata",
    "/kernel/metadata",
    "/memory/page_table",
    "/runtime/config",
    "/agent_registry",
    "/tool_registry",
    "/verifications",
    "/governance",
    "/event_log",
    "/provenance",
    "/verifier",
    "/secrets",
    "/policy",
    "/kernel",
    "/config",
)

_PROPOSAL_PREFIXES = ("/foundry/intakes", "/hivemind/claims")

_RULES = tuple(
    ProtectedRegionRule(
        rule_id=f"protected:{prefix}",
        prefix=prefix,
        kind=ProtectedRegionKind.protected,
        description=f"Blocks direct mutation operations under {prefix}.",
    )
    for prefix in _PROTECTED_PREFIXES
) + tuple(
    ProtectedRegionRule(
        rule_id=f"proposal:{prefix}",
        prefix=prefix,
        kind=ProtectedRegionKind.proposal,
        description=f"Allows scoped proposal operations under {prefix}.",
        allowed_proposal_operations=sorted(_PROPOSE_OPERATIONS),
    )
    for prefix in _PROPOSAL_PREFIXES
)


def evaluate_protected_region(path: str, operation: str, actor_scope: Any = None) -> ProtectedRegionDecision:
    original_path = path
    original_operation = operation
    normalized_operation = _normalize_operation(operation)
    normalized_path, path_blockers = _normalize_path(path)

    if path_blockers:
        return _decision(
            path=str(original_path),
            normalized_path=normalized_path,
            operation=str(original_operation),
            normalized_operation=normalized_operation,
            allowed=False,
            status=ProtectedRegionStatus.invalid,
            reason="Invalid protected-region path.",
            blockers=path_blockers,
        )

    if not normalized_operation:
        return _decision(
            path=str(original_path),
            normalized_path=normalized_path,
            operation=str(original_operation),
            normalized_operation=normalized_operation,
            allowed=False,
            status=ProtectedRegionStatus.invalid,
            reason="Invalid protected-region operation.",
            blockers=["operation must be a non-empty string"],
        )

    rule = _match_rule(normalized_path)
    if rule is None:
        return _decision(
            path=original_path,
            normalized_path=normalized_path,
            operation=original_operation,
            normalized_operation=normalized_operation,
            allowed=True,
            status=ProtectedRegionStatus.allowed,
            reason="Path does not match a protected or proposal-only region.",
        )

    if rule.kind is ProtectedRegionKind.protected:
        if normalized_operation in _READ_OPERATIONS:
            return _decision(
                path=original_path,
                normalized_path=normalized_path,
                operation=original_operation,
                normalized_operation=normalized_operation,
                allowed=True,
                status=ProtectedRegionStatus.allowed,
                matched_rule=rule.rule_id,
                matched_prefix=rule.prefix,
                reason="Read-like operation is outside this mutation-only policy.",
            )
        if normalized_operation in _MUTATION_OPERATIONS or normalized_operation in _PROPOSE_OPERATIONS:
            return _decision(
                path=original_path,
                normalized_path=normalized_path,
                operation=original_operation,
                normalized_operation=normalized_operation,
                allowed=False,
                status=ProtectedRegionStatus.blocked,
                matched_rule=rule.rule_id,
                matched_prefix=rule.prefix,
                reason="Mutation operation targets a protected region.",
                blockers=[f"{normalized_operation} targets protected prefix {rule.prefix}"],
            )
        return _decision(
            path=original_path,
            normalized_path=normalized_path,
            operation=original_operation,
            normalized_operation=normalized_operation,
            allowed=True,
            status=ProtectedRegionStatus.allowed,
            matched_rule=rule.rule_id,
            matched_prefix=rule.prefix,
            reason="Operation is not classified as a mutation by this registry.",
        )

    if normalized_operation not in _PROPOSE_OPERATIONS:
        return _decision(
            path=original_path,
            normalized_path=normalized_path,
            operation=original_operation,
            normalized_operation=normalized_operation,
            allowed=False,
            status=ProtectedRegionStatus.blocked,
            matched_rule=rule.rule_id,
            matched_prefix=rule.prefix,
            reason="Low-risk proposal region requires a proposal operation.",
            blockers=[f"{normalized_operation} is not a proposal operation for {rule.prefix}"],
        )

    allowed_regions = _extract_allowed_regions(actor_scope)
    if any(_proposal_scope_covers_path(normalized_path, allowed_region, rule.prefix) for allowed_region in allowed_regions):
        return _decision(
            path=original_path,
            normalized_path=normalized_path,
            operation=original_operation,
            normalized_operation=normalized_operation,
            allowed=True,
            status=ProtectedRegionStatus.allowed,
            matched_rule=rule.rule_id,
            matched_prefix=rule.prefix,
            reason="Proposal operation is scoped to an allowed low-risk region.",
        )

    return _decision(
        path=original_path,
        normalized_path=normalized_path,
        operation=original_operation,
        normalized_operation=normalized_operation,
        allowed=False,
        status=ProtectedRegionStatus.requires_scope,
        matched_rule=rule.rule_id,
        matched_prefix=rule.prefix,
        reason="Proposal operation requires actor scope for this low-risk region.",
        blockers=[f"{normalized_path} requires actor scope allowlist covering {rule.prefix}"],
    )


def protected_region_json_schema() -> dict[str, Any]:
    return TypeAdapter(ProtectedRegionRule | ProtectedRegionDecision).json_schema()


def _decision(
    *,
    path: str,
    normalized_path: str | None,
    operation: str,
    normalized_operation: str,
    allowed: bool,
    status: ProtectedRegionStatus,
    reason: str,
    matched_rule: str | None = None,
    matched_prefix: str | None = None,
    blockers: list[str] | None = None,
) -> ProtectedRegionDecision:
    return ProtectedRegionDecision(
        path=path,
        normalized_path=normalized_path,
        operation=operation,
        normalized_operation=normalized_operation,
        allowed=allowed,
        status=status,
        matched_rule=matched_rule,
        matched_prefix=matched_prefix,
        reason=reason,
        blockers=blockers or [],
        metadata=dict(_SAFETY_METADATA),
    )


def _normalize_operation(operation: str) -> str:
    if not isinstance(operation, str):
        return ""
    return operation.strip().lower()


def _normalize_path(path: str) -> tuple[str | None, list[str]]:
    if not isinstance(path, str) or not path:
        return None, ["path must be a non-empty string starting with '/'"]
    if not path.startswith("/"):
        return None, ["path must start with '/'"]

    segments = [segment for segment in path.split("/") if segment]
    if not segments:
        return "/", ["root path mutation is ambiguous"]
    if any(segment in {".", ".."} for segment in segments):
        return "/" + "/".join(segments), ["path must not contain '.' or '..' segments"]
    return "/" + "/".join(segments), []


def _match_rule(normalized_path: str | None) -> ProtectedRegionRule | None:
    if normalized_path is None:
        return None
    for rule in _RULES:
        if _path_has_prefix(normalized_path, rule.prefix):
            return rule
    return None


def _path_has_prefix(path: str, prefix: str) -> bool:
    return path == prefix or path.startswith(f"{prefix}/")


def _proposal_scope_covers_path(path: str, allowed_region: str, proposal_prefix: str) -> bool:
    return _path_has_prefix(allowed_region, proposal_prefix) and _path_has_prefix(path, allowed_region)


def _extract_allowed_regions(actor_scope: Any) -> list[str]:
    raw_regions: Any = []
    if isinstance(actor_scope, dict):
        raw_regions = actor_scope.get("allowed_regions", actor_scope.get("region_allowlist", []))
    elif isinstance(actor_scope, (list, tuple, set)):
        raw_regions = actor_scope

    normalized_regions: list[str] = []
    for region in raw_regions or []:
        normalized, blockers = _normalize_path(region)
        if normalized is not None and not blockers:
            normalized_regions.append(normalized)
    return normalized_regions
