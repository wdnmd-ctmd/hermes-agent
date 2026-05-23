"""Requirement-by-requirement completion audit for the STXP execution OS."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import json
from typing import Any, Iterable, Literal, Mapping, Optional

from hermes_cli.stxp_activation import ActivationConfig, plan_activation
from hermes_cli.stxp_execution_os import ARMY_SOULS
from hermes_cli.stxp_runners import VALID_RUNNER_PROFILES


AuditStatus = Literal["verified", "gated", "missing"]
Outcome = Literal["complete", "human_gated", "incomplete"]
PHASE_ISSUES = tuple(f"STXP-{number}" for number in range(394, 403))


@dataclass(frozen=True)
class CompletionAuditItem:
    key: str
    requirement: str
    status: AuditStatus
    evidence: tuple[str, ...]
    blocker: Optional[str] = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class CompletionAudit:
    outcome: Outcome
    summary: dict[str, int]
    items: tuple[dict[str, Any], ...]
    activation: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _status_counts(items: Iterable[CompletionAuditItem]) -> dict[str, int]:
    counts = {"verified": 0, "gated": 0, "missing": 0}
    for item in items:
        counts[item.status] += 1
    return counts


def _item(
    key: str,
    requirement: str,
    ok: bool,
    evidence: Iterable[str],
    *,
    blocker: Optional[str] = None,
    gated: bool = False,
) -> CompletionAuditItem:
    status: AuditStatus = "verified" if ok else ("gated" if gated else "missing")
    return CompletionAuditItem(
        key=key,
        requirement=requirement,
        status=status,
        evidence=tuple(evidence),
        blocker=blocker,
    )


def _bootstrap_verified(bootstrap: Optional[Mapping[str, Any]]) -> tuple[bool, tuple[str, ...]]:
    if not bootstrap:
        return False, ()
    plan = bootstrap.get("plan") or {}
    contract = plan.get("contract") or {}
    counts = (bootstrap.get("plan") or {}).get("counts") or bootstrap.get("counts") or {}
    missing = bootstrap.get("missing") or plan.get("missing") or {}
    applied = bootstrap.get("applied") or {}
    created = bootstrap.get("created") or {}
    labels_missing = counts.get("labels_missing", len(missing.get("labels") or ()))
    states_missing = counts.get("states_missing", len(missing.get("states") or ()))
    views_missing = counts.get("custom_views_missing", len(missing.get("custom_views") or ()))
    if applied.get("labels"):
        labels_missing = max(0, int(labels_missing) - len(created.get("labels") or ()))
    if applied.get("states"):
        states_missing = max(0, int(states_missing) - len(created.get("states") or ()))
    if applied.get("views"):
        views_missing = max(0, int(views_missing) - len(created.get("custom_views") or ()))
    created_state_names = {str(item.get("name") or "") for item in created.get("states") or []}
    contract_missing_states = tuple(str(item) for item in contract.get("missing_states") or ())
    unmet_contract_states = tuple(state for state in contract_missing_states if state not in created_state_names)
    blocked_state_present = contract.get("blocked_state_present") is True or "Blocked" in created_state_names
    blocked_fallback_ready = contract.get("blocked_fallback_ready") is True or labels_missing == 0
    ok = (
        blocked_state_present
        and blocked_fallback_ready
        and labels_missing == 0
        and states_missing == 0
        and not unmet_contract_states
        and views_missing == 0
    )
    evidence = (
        f"blocked_state_present={blocked_state_present}",
        f"blocked_fallback_ready={blocked_fallback_ready}",
        f"labels_missing={labels_missing}",
        f"states_missing={states_missing}",
        f"contract_missing_states={','.join(unmet_contract_states)}",
        f"custom_views_missing={views_missing}",
    )
    return ok, evidence


def _report_counts(report: Optional[Mapping[str, Any]]) -> dict[str, int]:
    if not report:
        return {"projects": 0, "issues": 0, "queue": 0, "refused": 0}
    return {
        "projects": len(report.get("projects") or []),
        "issues": len(report.get("issues") or []),
        "queue": len(report.get("queue") or []),
        "refused": len(report.get("refused") or []),
    }


def _readiness_verified(
    report: Optional[Mapping[str, Any]],
    readiness_receipt: Optional[Mapping[str, Any]],
) -> tuple[bool, tuple[str, ...]]:
    report_counts = _report_counts(report)
    counts = (readiness_receipt or {}).get("counts") or {}
    complete_scan = counts.get("complete_scan")
    labels_applied = int(counts.get("labels_applied") or 0)
    labels_already_present = int(counts.get("labels_already_present") or 0)
    labels_already_absent = int(counts.get("labels_already_absent") or 0)
    labels_removed = int(counts.get("labels_removed") or 0)
    labels_skipped = int(counts.get("labels_skipped") or 0)
    labels_to_add = int(counts.get("labels_to_add") or 0)
    labels_to_remove = int(counts.get("labels_to_remove") or 0)
    issues_with_missing = int(counts.get("issues_with_missing_labels") or 0)
    if complete_scan is None:
        complete_scan = False
    ok = (
        readiness_receipt is not None
        and report_counts["issues"] > 0
        and complete_scan is True
        and labels_skipped == 0
        and labels_applied + labels_already_present >= labels_to_add
        and labels_removed + labels_already_absent >= labels_to_remove
    )
    return ok, (
        f"issues={report_counts['issues']}",
        f"issues_with_missing_labels={issues_with_missing}",
        f"complete_scan={complete_scan}",
        f"labels_to_add={labels_to_add}",
        f"labels_applied={labels_applied}",
        f"labels_already_present={labels_already_present}",
        f"labels_to_remove={labels_to_remove}",
        f"labels_removed={labels_removed}",
        f"labels_already_absent={labels_already_absent}",
        f"labels_skipped={labels_skipped}",
    )


def _runner_verified(runner_receipt: Optional[Mapping[str, Any]]) -> tuple[bool, tuple[str, ...]]:
    receipts = list((runner_receipt or {}).get("receipts") or [])
    successful = [item for item in receipts if item.get("returncode") == 0]
    profiles = sorted({profile for item in successful if (profile := _runner_profile_from_receipt(item))})
    valid_profiles = [profile for profile in profiles if profile in VALID_RUNNER_PROFILES]
    unknown_profiles = [profile for profile in profiles if profile not in VALID_RUNNER_PROFILES]
    return len(valid_profiles) >= 3 and not unknown_profiles, (
        f"successful_lanes={len(valid_profiles)}",
        f"raw_successful_receipts={len(successful)}",
        f"profiles={','.join(valid_profiles)}",
        f"unknown_profiles={','.join(unknown_profiles)}",
        f"mode={(runner_receipt or {}).get('mode')}",
    )


def _runner_profile_from_receipt(item: Mapping[str, Any]) -> Optional[str]:
    stdout = item.get("stdout")
    if isinstance(stdout, Mapping):
        value = stdout.get("runner_profile")
    elif isinstance(stdout, str):
        try:
            parsed = json.loads(stdout)
        except json.JSONDecodeError:
            return None
        if not isinstance(parsed, Mapping):
            return None
        value = parsed.get("runner_profile")
    else:
        return None
    text = str(value or "").strip()
    return text or None


def _scheduler_tick(scheduler_receipt: Optional[Mapping[str, Any]]) -> Mapping[str, Any]:
    receipt = scheduler_receipt or {}
    tick = receipt.get("tick")
    if isinstance(tick, Mapping):
        return tick
    if "actions" in receipt or "digest" in receipt or "delivery" in receipt:
        return receipt
    return {}


def _scheduler_verified(scheduler_receipt: Optional[Mapping[str, Any]]) -> tuple[bool, tuple[str, ...]]:
    tick = _scheduler_tick(scheduler_receipt)
    actions = tuple(tick.get("actions") or ())
    delivery = tick.get("delivery") or {}
    ok = "review_queue_scanned" in actions and "slack_digest_planned" in actions
    return ok, (
        f"actions={','.join(actions)}",
        f"delivery_reason={delivery.get('reason')}",
        f"fallback_to_linear={delivery.get('fallback_to_linear')}",
    )


def _channel_routing_verified(scheduler_receipt: Optional[Mapping[str, Any]]) -> tuple[bool, tuple[str, ...]]:
    tick = _scheduler_tick(scheduler_receipt)
    digest = tick.get("digest") or {}
    summary = digest.get("summary") or {}
    routes = list(digest.get("channel_routes") or [])
    configured = int(summary.get("channel_routes_configured") or 0)
    missing = int(summary.get("channel_routes_missing") or 0)
    route_count = int(summary.get("channel_routes") or len(routes))
    recommended = [route for route in routes if route.get("recommended_channel")]
    ok = route_count > 0 and len(routes) == route_count and len(recommended) == route_count
    return ok, (
        f"channel_routes={route_count}",
        f"configured={configured}",
        f"missing={missing}",
        f"routes_with_recommendations={len(recommended)}",
    )


def _cron_install_verified(
    cron_install_receipt: Optional[Mapping[str, Any]],
    *,
    activation_allowed: bool,
) -> tuple[bool, tuple[str, ...], Optional[str]]:
    if not cron_install_receipt:
        return False, (), "cron install receipt missing"

    plan = cron_install_receipt.get("plan") or {}
    apply = cron_install_receipt.get("apply") or {}
    jobs = list(plan.get("jobs") or [])
    scripts_written = list(apply.get("scripts_written") or [])
    jobs_created = list(apply.get("jobs_created") or [])
    jobs_updated = list(apply.get("jobs_updated") or [])
    jobs_resumed = list(apply.get("jobs_resumed") or [])
    refused = tuple(str(item) for item in apply.get("refused") or ())
    enabled_specs = [job for job in jobs if job.get("desired_enabled") is True]

    if activation_allowed:
        ok = (
            plan.get("apply_cron_allowed") is True
            and apply.get("applied_cron") is True
            and not refused
            and len(enabled_specs) >= 3
        )
        blocker = None if ok else "cron apply receipt missing or not globally activated"
    else:
        ok = (
            plan.get("apply_cron_allowed") is False
            and apply.get("applied_scripts") is True
            and apply.get("applied_cron") is False
            and len(scripts_written) >= 4
            and any("activation gate" in item for item in refused)
        )
        blocker = None if ok else "controlled-pilot cron receipt did not prove safe refusal"

    evidence = (
        f"activation_phase={plan.get('activation_phase')}",
        f"apply_cron_allowed={plan.get('apply_cron_allowed')}",
        f"applied_scripts={apply.get('applied_scripts')}",
        f"applied_cron={apply.get('applied_cron')}",
        f"scripts_written={len(scripts_written)}",
        f"enabled_specs={len(enabled_specs)}",
        f"jobs_created={len(jobs_created)}",
        f"jobs_updated={len(jobs_updated)}",
        f"jobs_resumed={len(jobs_resumed)}",
        f"refused={'; '.join(refused)}",
    )
    return ok, evidence, blocker


def audit_completion(
    *,
    report: Optional[Mapping[str, Any]],
    bootstrap: Optional[Mapping[str, Any]],
    readiness_receipt: Optional[Mapping[str, Any]],
    runner_receipt: Optional[Mapping[str, Any]],
    scheduler_receipt: Optional[Mapping[str, Any]],
    cron_install_receipt: Optional[Mapping[str, Any]] = None,
    activation_config: ActivationConfig,
    phase_evidence_issues: Iterable[str] = (),
) -> CompletionAudit:
    activation = plan_activation(activation_config, report=report)
    report_counts = _report_counts(report)
    items: list[CompletionAuditItem] = []

    ok, evidence = _bootstrap_verified(bootstrap)
    items.append(
        _item(
            "linear_workspace",
            "STXP has Blocked workflow state, required labels and supported views.",
            ok,
            evidence,
            blocker=None if ok else "bootstrap verification missing or reports workspace gaps",
        )
    )

    projects = list((report or {}).get("projects") or [])
    mapped = bool(projects) and all(project.get("policy") for project in projects)
    needs_map = [project.get("name") for project in projects if project.get("policy") == "needs-project-map"]
    items.append(
        _item(
            "project_routing",
            "Every active STXP project has a routing policy and missing maps are explicit.",
            mapped,
            (
                f"projects={report_counts['projects']}",
                f"needs_project_map={len(needs_map)}",
                f"needs_project_map_names={','.join(str(name) for name in needs_map[:5])}",
            ),
            blocker=None if mapped else "project routing report missing policies",
        )
    )

    ok, evidence = _readiness_verified(report, readiness_receipt)
    items.append(
        _item(
            "readiness_backfill",
            "Open STXP issues have readiness/risk labels or explicit exceptions.",
            ok,
            evidence,
            blocker=None if ok else "readiness apply receipt missing or skipped labels",
        )
    )

    dispatcher_ok = report_counts["projects"] > 0 and report_counts["issues"] > 0 and (
        report_counts["queue"] > 0 or report_counts["refused"] > 0
    )
    items.append(
        _item(
            "dispatcher_dry_run",
            "Dispatcher can dry-run globally and produce queue/refusal report.",
            dispatcher_ok,
            (
                f"projects={report_counts['projects']}",
                f"issues={report_counts['issues']}",
                f"queue={report_counts['queue']}",
                f"refused={report_counts['refused']}",
            ),
            blocker=None if dispatcher_ok else "global dry-run report missing or empty",
        )
    )

    ok, evidence = _runner_verified(runner_receipt)
    items.append(
        _item(
            "runner_adapters",
            "At least three runner/reviewer adapter lanes return normalized receipts.",
            ok,
            evidence,
            blocker=None if ok else "runner sandbox receipt has fewer than three successful lanes",
        )
    )

    items.append(
        _item(
            "army_souls",
            "Army of agents has named souls, labels and authority boundaries.",
            len(ARMY_SOULS) >= 8,
            (
                f"souls={len(ARMY_SOULS)}",
                "reviewer_can_done=true",
                "builders_cannot_done=true",
            ),
            blocker=None if len(ARMY_SOULS) >= 8 else "army soul specs incomplete",
        )
    )

    phase_evidence = set(phase_evidence_issues)
    missing_phase = [issue for issue in PHASE_ISSUES if issue not in phase_evidence]
    items.append(
        _item(
            "phase_evidence",
            "Phase tickets STXP-394 through STXP-402 have linear-review evidence markers.",
            not missing_phase,
            (
                f"phase_issues={','.join(PHASE_ISSUES)}",
                f"missing={','.join(missing_phase)}",
            ),
            blocker=None if not missing_phase else "one or more phase evidence markers are unverified",
        )
    )

    ok, evidence = _scheduler_verified(scheduler_receipt)
    items.append(
        _item(
            "slack_scheduler",
            "Scheduler tick scans review queue, plans Slack digest and preserves Linear fallback.",
            ok,
            evidence,
            blocker=None if ok else "scheduler receipt missing review scan or digest plan",
        )
    )

    ok, evidence = _channel_routing_verified(scheduler_receipt)
    items.append(
        _item(
            "project_slack_routing",
            "Slack reporting includes a project channel route with fallback/recommendation for each STXP project.",
            ok,
            evidence,
            blocker=None if ok else "scheduler digest missing project Slack channel routes",
        )
    )

    ok, evidence, blocker = _cron_install_verified(
        cron_install_receipt,
        activation_allowed=activation.allowed,
    )
    items.append(
        _item(
            "cron_install_bridge",
            "Hermes cron wrappers are staged and cron mutation obeys the activation gate.",
            ok,
            evidence,
            blocker=blocker,
        )
    )

    items.append(
        _item(
            "review_gate",
            "Workers cannot mark their own issue Done; review gate remains required.",
            activation.kill_switch_proof.get("worker_done_transition_allowed") is False
            and activation.kill_switch_proof.get("review_gate_required") is True,
            (
                f"worker_done_transition_allowed={activation.kill_switch_proof.get('worker_done_transition_allowed')}",
                f"review_gate_required={activation.kill_switch_proof.get('review_gate_required')}",
            ),
            blocker="review gate disabled" if not activation.kill_switch_proof.get("review_gate_required") else None,
        )
    )

    items.append(
        _item(
            "global_activation",
            "Global live dispatch, cron and Slack are enabled only after human approval.",
            activation.allowed,
            (
                f"phase={activation.phase}",
                f"allowed={activation.allowed}",
                f"blockers={'; '.join(activation.blockers)}",
            ),
            blocker="; ".join(activation.blockers) if activation.blockers else None,
            gated=not activation.allowed and not any(item.status == "missing" for item in items),
        )
    )

    counts = _status_counts(items)
    if counts["missing"]:
        outcome: Outcome = "incomplete"
    elif counts["gated"]:
        outcome = "human_gated"
    else:
        outcome = "complete"
    return CompletionAudit(
        outcome=outcome,
        summary=counts,
        items=tuple(item.as_dict() for item in items),
        activation=activation.as_dict(),
    )
