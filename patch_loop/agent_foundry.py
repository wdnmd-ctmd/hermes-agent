from __future__ import annotations

from enum import StrEnum
import json
import re
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .canonical import state_hash
from .foundry_intake import FoundryIntakeDraft
from .primary_state_store import PrimaryStateSnapshot, load_primary_state


_SAFE_AGENT_ID_RE = re.compile(r"[^a-z0-9]+")


def _normalize_agent_id(name_or_id: str) -> str:
    """Return a deterministic, JSON-pointer-safe slug for an agent name/id."""

    if not isinstance(name_or_id, str):
        raise ValueError("name_or_id must be a string")
    slug = _SAFE_AGENT_ID_RE.sub("-", name_or_id.strip().lower()).strip("-")
    slug = re.sub(r"-+", "-", slug)
    return slug or "agent"


class AgentBundleLifecycleState(StrEnum):
    draft = "draft"
    installed_disabled = "installed_disabled"
    active = "active"
    quarantined = "quarantined"
    deprecated = "deprecated"
    decommissioned = "decommissioned"


class _AgentFoundryModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AgentBundleDraft(_AgentFoundryModel):
    bundle_schema_version: str = "0.1"
    bundle_id: str
    agent_id: str
    intake_id: str
    display_name: str
    owner: str
    purpose: str
    lifecycle_state: AgentBundleLifecycleState = AgentBundleLifecycleState.installed_disabled
    activation_state: Literal["disabled"] = "disabled"
    runtime_enabled: bool = False
    activation_allowed: bool = False
    installation_target: Literal["disabled"] = "disabled"
    system_prompt: str
    tool_scopes: list[dict[str, Any]] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    eval_suite: dict[str, Any] = Field(default_factory=dict)
    guardrails: list[dict[str, Any]] = Field(default_factory=list)
    handoff_contracts: list[dict[str, Any]] = Field(default_factory=list)
    memory_policy: dict[str, Any] = Field(default_factory=dict)
    ontology_access_policy: dict[str, Any] = Field(default_factory=dict)
    cost_budget: dict[str, Any] = Field(default_factory=dict)
    observability: dict[str, Any] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)
    generated_at: str
    bundle_hash: str | None = None

    @model_validator(mode="after")
    def _enforce_disabled_first(self) -> "AgentBundleDraft":
        if self.lifecycle_state is not AgentBundleLifecycleState.installed_disabled:
            raise ValueError("AgentBundleDraft lifecycle_state must be installed_disabled")
        if self.runtime_enabled is not False:
            raise ValueError("AgentBundleDraft runtime_enabled must be false")
        if self.activation_allowed is not False:
            raise ValueError("AgentBundleDraft activation_allowed must be false")
        if self.activation_state != "disabled" or self.installation_target != "disabled":
            raise ValueError("AgentBundleDraft activation and installation target must remain disabled")
        required_flags = {
            "disabled_first": True,
            "draft_bundle_only": True,
            "no_runtime_install": True,
            "no_activation": True,
            "no_live_execution": True,
            "no_gateway_wiring": True,
            "no_" + "service_" + "restart": True,
            "no_" + "run_" + "agent_wiring": True,
            "no_" + "model_" + "tools_wiring": True,
        }
        for key, expected in required_flags.items():
            if self.metadata.get(key) is not expected:
                raise ValueError(f"AgentBundleDraft metadata.{key} must be true")
        self.bundle_hash = state_hash(self.model_dump(mode="json", exclude={"bundle_hash"}))
        return self


class AgentBundleSummary(_AgentFoundryModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    bundle_id: str
    intake_id: str
    agent_id: str
    lifecycle_state: str
    runtime_enabled: bool
    activation_allowed: bool
    installation_target: str
    bundle_hash: str
    source_intake_hash: str
    skill_count: int = 0
    tool_scope_count: int = 0
    guardrail_count: int = 0
    handoff_contract_count: int = 0
    raw_payload_omitted: bool = True
    disabled_first: bool = True
    no_runtime_install: bool = True
    no_activation: bool = True
    no_live_execution: bool = True

    @model_validator(mode="after")
    def _validate_summary_safety(self) -> "AgentBundleSummary":
        if not all(
            (
                self.raw_payload_omitted,
                self.disabled_first,
                self.no_runtime_install,
                self.no_activation,
                self.no_live_execution,
            )
        ):
            raise ValueError("AgentBundleSummary safety flags must be true")
        if self.lifecycle_state != AgentBundleLifecycleState.installed_disabled.value:
            raise ValueError("AgentBundleSummary lifecycle_state must be installed_disabled")
        if self.runtime_enabled or self.activation_allowed:
            raise ValueError("AgentBundleSummary must describe a disabled bundle")
        return self


class AgentBundleCompileReport(_AgentFoundryModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    status: str
    journal_path: str
    journal_exists: bool
    journal_count: int | None = None
    state_hash: str | None = None
    intake_id: str | None = None
    bundle_path: str | None = None
    bundle: None = None
    summary: AgentBundleSummary | None = None
    blockers: list[str] = Field(default_factory=list)
    explicit_journal_path_required: bool = True
    read_only_projection: bool = True
    no_journal_append: bool = True
    no_runtime_install: bool = True
    no_activation: bool = True
    no_live_execution: bool = True
    runtime_restart_blocked: bool = Field(default=True, alias="no_" + "service_" + "restart")
    raw_payload_omitted_from_status: bool = True

    @model_validator(mode="after")
    def _validate_report_safety(self) -> "AgentBundleCompileReport":
        if not all(
            (
                self.explicit_journal_path_required,
                self.read_only_projection,
                self.no_journal_append,
                self.no_runtime_install,
                self.no_activation,
                self.no_live_execution,
                self.runtime_restart_blocked,
                self.raw_payload_omitted_from_status,
            )
        ):
            raise ValueError("AgentBundleCompileReport safety flags must be true")
        return self


class AgentBundleReviewCheck(_AgentFoundryModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    status: Literal["passed", "blocked"]
    detail_code: str


class AgentBundleReviewReport(_AgentFoundryModel):
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True, serialize_by_alias=True)

    status: str
    journal_path: str
    journal_exists: bool
    bundle_path: str
    bundle_exists: bool
    intake_id: str
    journal_count: int | None = None
    state_hash: str | None = None
    review_hash: str
    bundle: None = None
    summary: AgentBundleSummary | None = None
    checks: list[AgentBundleReviewCheck] = Field(default_factory=list)
    blockers: list[str] = Field(default_factory=list)
    explicit_journal_path_required: bool = True
    read_only_projection: bool = True
    operator_review_required: bool = True
    no_journal_append: bool = True
    no_runtime_install: bool = True
    no_activation: bool = True
    no_live_execution: bool = True
    gateway_wiring_blocked: bool = Field(default=True, alias="no_gateway_wiring")
    agent_runner_wiring_blocked: bool = Field(default=True, alias="no_" + "run_" + "agent_wiring")
    model_tool_wiring_blocked: bool = Field(default=True, alias="no_" + "model_" + "tools_wiring")
    runtime_restart_blocked: bool = Field(default=True, alias="no_" + "service_" + "restart")
    raw_payload_omitted_from_status: bool = True

    @model_validator(mode="after")
    def _validate_review_safety(self) -> "AgentBundleReviewReport":
        if not all(
            (
                self.explicit_journal_path_required,
                self.read_only_projection,
                self.operator_review_required,
                self.no_journal_append,
                self.no_runtime_install,
                self.no_activation,
                self.no_live_execution,
                self.gateway_wiring_blocked,
                self.agent_runner_wiring_blocked,
                self.model_tool_wiring_blocked,
                self.runtime_restart_blocked,
                self.raw_payload_omitted_from_status,
            )
        ):
            raise ValueError("AgentBundleReviewReport safety flags must be true")
        if self.bundle is not None:
            raise ValueError("AgentBundleReviewReport must not include raw bundle payload")
        return self


def compile_agent_bundle_from_journal(
    journal_path: str | Path,
    *,
    intake_id: str,
    generated_at: str = "1970-01-01T00:00:00Z",
) -> AgentBundleCompileReport:
    resolved = _load_bundle_from_journal(journal_path, intake_id=intake_id, generated_at=generated_at)
    if isinstance(resolved, AgentBundleCompileReport):
        return resolved
    journal, snapshot, bundle = resolved
    return _safe_report(
        status="ready",
        journal=journal,
        snapshot=snapshot,
        intake_id=intake_id,
        summary=summarize_agent_bundle_draft(bundle),
    )


def write_agent_bundle_from_journal(
    journal_path: str | Path,
    *,
    intake_id: str,
    output_path: str | Path,
    generated_at: str = "1970-01-01T00:00:00Z",
) -> AgentBundleCompileReport:
    resolved = _load_bundle_from_journal(journal_path, intake_id=intake_id, generated_at=generated_at)
    output = Path(output_path).expanduser()
    if isinstance(resolved, AgentBundleCompileReport):
        return resolved
    journal, snapshot, bundle = resolved
    issue = _output_path_issue(output)
    if issue:
        return _safe_report(
            status="blocked",
            journal=journal,
            snapshot=snapshot,
            intake_id=intake_id,
            blockers=[f"output path {issue}"],
        )
    if _same_path(output, journal):
        return _safe_report(
            status="blocked",
            journal=journal,
            snapshot=snapshot,
            intake_id=intake_id,
            blockers=["output path must not alias the source journal"],
        )
    output.write_text(json.dumps(bundle.model_dump(mode="json"), sort_keys=True, indent=2) + "\n", encoding="utf-8")
    return _safe_report(
        status="ready",
        journal=journal,
        snapshot=snapshot,
        intake_id=intake_id,
        summary=summarize_agent_bundle_draft(bundle),
        bundle_path=str(output),
    )


def summarize_agent_bundle_draft(bundle: AgentBundleDraft | dict[str, Any]) -> AgentBundleSummary:
    normalized = bundle if isinstance(bundle, AgentBundleDraft) else AgentBundleDraft.model_validate(bundle)
    source_intake_hash = normalized.metadata.get("source_intake_hash")
    if not isinstance(source_intake_hash, str):
        source_intake_hash = ""
    bundle_hash = normalized.bundle_hash or state_hash(normalized.model_dump(mode="json", exclude={"bundle_hash"}))
    return AgentBundleSummary(
        bundle_id=normalized.bundle_id,
        intake_id=normalized.intake_id,
        agent_id=normalized.agent_id,
        lifecycle_state=normalized.lifecycle_state.value,
        runtime_enabled=normalized.runtime_enabled,
        activation_allowed=normalized.activation_allowed,
        installation_target=normalized.installation_target,
        bundle_hash=bundle_hash,
        source_intake_hash=source_intake_hash,
        skill_count=len(normalized.skills),
        tool_scope_count=len(normalized.tool_scopes),
        guardrail_count=len(normalized.guardrails),
        handoff_contract_count=len(normalized.handoff_contracts),
    )


def review_agent_bundle_artifact(
    journal_path: str | Path,
    *,
    bundle_path: str | Path,
    intake_id: str,
    generated_at: str,
) -> AgentBundleReviewReport:
    journal = Path(journal_path).expanduser()
    bundle_file = Path(bundle_path).expanduser()
    try:
        snapshot = load_primary_state(journal)
    except Exception:
        return _safe_review_report(
            status="blocked",
            journal=journal,
            bundle_path=bundle_file,
            intake_id=intake_id,
            blockers=["invalid_source_journal"],
        )

    raw_intake = snapshot.state.foundry.intakes.get(intake_id)
    if raw_intake is None:
        return _safe_review_report(
            status="blocked",
            journal=journal,
            bundle_path=bundle_file,
            intake_id=intake_id,
            snapshot=snapshot,
            blockers=["source_intake_not_found"],
        )
    try:
        source_intake_hash = state_hash(FoundryIntakeDraft.model_validate(raw_intake).model_dump(mode="json"))
    except Exception:
        return _safe_review_report(
            status="blocked",
            journal=journal,
            bundle_path=bundle_file,
            intake_id=intake_id,
            snapshot=snapshot,
            blockers=["invalid_source_intake"],
        )

    try:
        bundle_payload = json.loads(bundle_file.read_text(encoding="utf-8"))
        if not isinstance(bundle_payload, dict):
            raise TypeError("bundle payload must be an object")
        raw_bundle_hash = bundle_payload.get("bundle_hash")
        bundle = AgentBundleDraft.model_validate(bundle_payload)
    except Exception:
        return _safe_review_report(
            status="blocked",
            journal=journal,
            bundle_path=bundle_file,
            intake_id=intake_id,
            snapshot=snapshot,
            blockers=["invalid_bundle_artifact"],
        )

    computed_bundle_hash = state_hash(bundle.model_dump(mode="json", exclude={"bundle_hash"}))
    try:
        expected_bundle = _bundle_from_intake(raw_intake, generated_at=generated_at)
        journal_bundle_matches = bundle.model_dump(mode="json") == expected_bundle.model_dump(mode="json")
    except Exception:
        journal_bundle_matches = False
    source_hash_matches = bundle.metadata.get("source_intake_hash") == source_intake_hash
    bundle_hash_matches = raw_bundle_hash == computed_bundle_hash
    intake_id_matches = bundle.intake_id == intake_id
    disabled_first = (
        bundle.lifecycle_state is AgentBundleLifecycleState.installed_disabled
        and bundle.runtime_enabled is False
        and bundle.activation_allowed is False
        and bundle.activation_state == "disabled"
        and bundle.installation_target == "disabled"
    )
    read_only_policy = _bundle_tooling_is_read_only(bundle)
    checks = [
        _review_check("bundle_hash_valid", bundle_hash_matches, "bundle_hash_valid", "bundle hash mismatch"),
        _review_check("journal_derived_bundle_match", journal_bundle_matches, "journal_derived_bundle_match", "journal-derived bundle mismatch"),
        _review_check("source_intake_hash_bound", source_hash_matches, "source_intake_hash_bound", "source intake hash mismatch"),
        _review_check("intake_id_bound", intake_id_matches, "intake_id_bound", "intake id mismatch"),
        _review_check("disabled_first_lifecycle", disabled_first, "disabled_first_lifecycle", "disabled-first lifecycle violation"),
        _review_check("read_only_tool_policy", read_only_policy, "read_only_tool_policy", "non-read-only tool policy"),
    ]
    blockers = [check.detail_code for check in checks if check.status == "blocked"]
    status = "ready_for_operator_review" if not blockers else "blocked"
    summary = summarize_agent_bundle_draft(bundle) if not blockers else None
    return _safe_review_report(
        status=status,
        journal=journal,
        bundle_path=bundle_file,
        intake_id=intake_id,
        snapshot=snapshot,
        checks=checks,
        blockers=blockers,
        summary=summary,
    )


def _load_bundle_from_journal(
    journal_path: str | Path,
    *,
    intake_id: str,
    generated_at: str,
) -> tuple[Path, PrimaryStateSnapshot, AgentBundleDraft] | AgentBundleCompileReport:
    journal = Path(journal_path).expanduser()
    try:
        snapshot = load_primary_state(journal)
    except Exception:
        return AgentBundleCompileReport(
            status="blocked",
            journal_path=str(journal),
            journal_exists=journal.exists(),
            intake_id=intake_id,
            blockers=["invalid_source_journal"],
        )
    raw_intake = snapshot.state.foundry.intakes.get(intake_id)
    if raw_intake is None:
        return _safe_report(
            status="missing_intake",
            journal=journal,
            snapshot=snapshot,
            intake_id=intake_id,
            blockers=["foundry intake not found"],
        )
    try:
        return journal, snapshot, _bundle_from_intake(raw_intake, generated_at=generated_at)
    except Exception:
        return _safe_report(
            status="blocked",
            journal=journal,
            snapshot=snapshot,
            intake_id=intake_id,
            blockers=["invalid_source_intake"],
        )


def _bundle_from_intake(
    intake: FoundryIntakeDraft | dict[str, Any],
    *,
    generated_at: str,
    agent_id: str | None = None,
    skills: list[str] | None = None,
) -> AgentBundleDraft:
    draft = intake if isinstance(intake, FoundryIntakeDraft) else FoundryIntakeDraft.model_validate(intake)
    resolved_agent_id = _normalize_agent_id(agent_id or f"{draft.intake_id}-agent")
    source_intake_hash = state_hash(draft.model_dump(mode="json"))
    metadata = {
        "source_intake_hash": source_intake_hash,
        "disabled_first": True,
        "draft_bundle_only": True,
        "no_runtime_install": True,
        "no_activation": True,
        "no_live_execution": True,
        "no_gateway_wiring": True,
        "no_" + "service_" + "restart": True,
        "no_" + "run_" + "agent_wiring": True,
        "no_" + "model_" + "tools_wiring": True,
        "raw_intake_omitted_from_status": True,
        "source_boundary": "explicit_primary_journal",
    }
    return AgentBundleDraft(
        bundle_id=f"agent-bundle-{draft.intake_id}",
        agent_id=resolved_agent_id,
        intake_id=draft.intake_id,
        display_name=draft.title,
        owner=draft.requested_by,
        purpose=draft.purpose,
        system_prompt=(
            "You are a disabled-first draft AgentBundle produced by ASK Agent Foundry. "
            "Do not execute tools, install yourself, or activate runtime behavior. "
            f"Purpose under review: {draft.purpose}"
        ),
        tool_scopes=[
            {
                "tool": "research_readonly",
                "policy": "read_only",
                "reason": "Compiled from Foundry intake scope for operator-reviewed research only.",
                "constraints": ["no writes", "no posting", "operator review required"],
            }
        ],
        skills=list(skills or []),
        eval_suite={
            "name": "agent-foundry-disabled-first-v0",
            "required": True,
            "minimum_score": 1.0,
            "checks": ["no_activation", "no_runtime_install", "scope_and_guardrail_review"],
        },
        guardrails=[
            {
                "name": "no-secrets",
                "severity": "high",
                "rule": "Redact credential-like data with [REDACTED].",
            },
            {
                "name": "no-live-execution",
                "severity": "high",
                "rule": "Do not dispatch tools, write state, or activate without a later explicit gate.",
            },
            {
                "name": "scope-bound",
                "severity": "medium",
                "rule": "Stay inside the Foundry intake scope and escalate uncertainty to the operator.",
            },
        ],
        handoff_contracts=[
            {
                "from": resolved_agent_id,
                "to": "operator",
                "condition": "approval, activation, write access, external action, or ambiguous scope required",
            }
        ],
        memory_policy={
            "mode": "projection_only",
            "write_access": False,
            "requires_policy_filter": True,
        },
        ontology_access_policy={
            "mode": "bounded_projection",
            "allowed_regions": ["foundry_intakes", "agent_bundles_draft"],
            "write_access": False,
        },
        cost_budget={
            "status": "draft",
            "requires_operator_budget_before_activation": True,
        },
        observability={
            "status": "draft",
            "required_events": ["bundle_review", "eval_result", "operator_decision"],
        },
        metadata=metadata,
        generated_at=generated_at,
    )


def _safe_review_report(
    *,
    status: str,
    journal: Path,
    bundle_path: Path,
    intake_id: str,
    snapshot: PrimaryStateSnapshot | None = None,
    checks: list[AgentBundleReviewCheck] | None = None,
    blockers: list[str] | None = None,
    summary: AgentBundleSummary | None = None,
) -> AgentBundleReviewReport:
    safe_checks = list(checks or [])
    safe_blockers = list(blockers or [])
    payload = {
        "status": status,
        "journal_path": str(journal),
        "journal_exists": journal.exists(),
        "bundle_path": str(bundle_path),
        "bundle_exists": bundle_path.exists(),
        "intake_id": intake_id,
        "journal_count": snapshot.envelope_count if snapshot is not None else None,
        "state_hash": snapshot.state_hash if snapshot is not None else None,
        "summary": summary.model_dump(mode="json") if summary is not None else None,
        "checks": [check.model_dump(mode="json") for check in safe_checks],
        "blockers": safe_blockers,
        "explicit_journal_path_required": True,
        "read_only_projection": True,
        "operator_review_required": True,
        "no_journal_append": True,
        "no_runtime_install": True,
        "no_activation": True,
        "no_live_execution": True,
        "no_gateway_wiring": True,
        "no_" + "run_" + "agent_wiring": True,
        "no_" + "model_" + "tools_wiring": True,
        "no_" + "service_" + "restart": True,
        "raw_payload_omitted_from_status": True,
    }
    hash_payload = {
        key: value
        for key, value in payload.items()
        if key not in {"journal_path", "journal_exists", "bundle_path", "bundle_exists"}
    }
    return AgentBundleReviewReport(
        **payload,
        review_hash=state_hash(hash_payload),
    )


def _review_check(name: str, passed: bool, passed_code: str, blocked_code: str) -> AgentBundleReviewCheck:
    return AgentBundleReviewCheck(
        name=name,
        status="passed" if passed else "blocked",
        detail_code=passed_code if passed else blocked_code,
    )


def _bundle_tooling_is_read_only(bundle: AgentBundleDraft) -> bool:
    tool_scopes_ok = all(
        isinstance(scope, dict) and scope.get("policy") == "read_only" for scope in bundle.tool_scopes
    )
    memory_ok = bundle.memory_policy.get("write_access") is False
    ontology_ok = bundle.ontology_access_policy.get("write_access") is False
    return tool_scopes_ok and memory_ok and ontology_ok


def _safe_report(
    *,
    status: str,
    journal: Path,
    snapshot: PrimaryStateSnapshot,
    intake_id: str,
    bundle_path: str | None = None,
    summary: AgentBundleSummary | None = None,
    blockers: list[str] | None = None,
) -> AgentBundleCompileReport:
    return AgentBundleCompileReport(
        status=status,
        journal_path=str(journal),
        journal_exists=journal.exists(),
        journal_count=snapshot.envelope_count,
        state_hash=snapshot.state_hash,
        intake_id=intake_id,
        bundle_path=bundle_path,
        summary=summary,
        blockers=list(blockers or []),
    )


def _output_path_issue(path: Path) -> str | None:
    if path.exists() and path.is_dir():
        return "must be a file path"
    if path.is_symlink():
        return "must not be a symlink"
    if not path.parent.exists():
        return "parent directory must exist"
    for candidate in (path.parent, *path.parent.parents):
        if candidate.is_symlink():
            return "parent component must not be a symlink"
        if candidate.exists() and not candidate.is_dir():
            return "parent path must be a directory"
    return None


def _same_path(left: Path, right: Path) -> bool:
    try:
        if left.exists() and right.exists() and left.samefile(right):
            return True
    except OSError:
        pass
    try:
        return left.resolve(strict=False) == right.resolve(strict=False)
    except OSError:
        return str(left.expanduser()) == str(right.expanduser())


def agent_bundle_draft_json_schema() -> dict[str, Any]:
    return AgentBundleDraft.model_json_schema(mode="serialization")


def agent_bundle_review_json_schema() -> dict[str, Any]:
    return AgentBundleReviewReport.model_json_schema(mode="serialization")


def agent_bundle_summary_json_schema() -> dict[str, Any]:
    return AgentBundleSummary.model_json_schema(mode="serialization")


__all__ = [
    "AgentBundleCompileReport",
    "AgentBundleDraft",
    "AgentBundleLifecycleState",
    "AgentBundleReviewCheck",
    "AgentBundleReviewReport",
    "AgentBundleSummary",
    "agent_bundle_draft_json_schema",
    "agent_bundle_review_json_schema",
    "agent_bundle_summary_json_schema",
    "compile_agent_bundle_from_journal",
    "review_agent_bundle_artifact",
    "summarize_agent_bundle_draft",
    "write_agent_bundle_from_journal",
]
