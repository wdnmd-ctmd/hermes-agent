"""Activation gates for the STXP global execution OS."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
import shlex
import sys
from typing import Any, Mapping, Optional

from hermes_cli.stxp_execution_os import DispatchPolicy
from hermes_cli.stxp_reporting import SchedulerPolicy, plan_project_channel_routes


DEFAULT_REPO_ROOT = Path(__file__).resolve().parents[1]
PILOT_PROJECTS = ("HERMES", "[ops] Daily Sweep")
DEFAULT_MASTER_ISSUE = "STXP-304"
DEFAULT_ACTIVATION_BLOCKER_ISSUE = "STXP-415"


@dataclass(frozen=True)
class ActivationConfig:
    human_approved: bool = False
    reviewer_accepted_controlled_pilot: bool = False
    linear_evidence_reliable: bool = False
    global_dispatch_enabled: bool = False
    dry_run_only: bool = True
    cron_enabled: bool = False
    slack_webhook_configured: bool = False
    linear_only_reporting_approved: bool = False
    max_concurrent_workers: int = 0
    daily_budget_usd: Optional[float] = None
    pilot_projects: tuple[str, ...] = PILOT_PROJECTS

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class CronJobSpec:
    name: str
    schedule: str
    command: str
    enabled: bool
    no_agent: bool
    profile: str
    reason: str

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ActivationPlan:
    phase: str
    allowed: bool
    blockers: tuple[str, ...]
    warnings: tuple[str, ...]
    required_human_actions: tuple[str, ...]
    kill_switch_proof: dict[str, Any]
    cron_jobs: tuple[dict[str, Any], ...]
    scheduler_policy: dict[str, Any]
    report_summary: dict[str, Any]
    config: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ActivationRequest:
    master_issue: str
    blocker_issue: str
    title: str
    decision: str
    current_truth: dict[str, Any]
    required_decisions: tuple[str, ...]
    guarded_commands: tuple[str, ...]
    refusal_conditions: tuple[str, ...]
    post_approval_checks: tuple[str, ...]
    activation_plan: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def build_scheduler_cron_jobs(
    *,
    repo_root: Path = DEFAULT_REPO_ROOT,
    reports_dir: Optional[Path] = None,
    receipts_dir: Optional[Path] = None,
    enabled: bool = False,
    deliver_slack: bool = False,
) -> tuple[CronJobSpec, ...]:
    """Return the cron jobs required for unattended STXP operation.

    The specs are intentionally disabled unless the activation gate is already
    approved. They are command receipts, not a mutation of Hermes cron storage.
    """

    reports_arg = _runtime_dir_arg(reports_dir, "snapshots")
    receipts_arg = _runtime_dir_arg(receipts_dir, "scheduler")
    python_bin = _python_invocation(repo_root)
    reporting_flags = ""
    if enabled:
        reporting_flags = f" --commit-linear-evidence --linear-evidence-issue {DEFAULT_MASTER_ISSUE}"
        if deliver_slack:
            reporting_flags = f"{reporting_flags} --deliver-slack"
    return (
        CronJobSpec(
            name="stxp-linear-snapshot-classifier",
            schedule="*/30 8-20 * * 1-6",
            command=f"{python_bin} -m hermes_cli.stxp_linear_snapshot --out-dir {reports_arg} --json",
            enabled=enabled,
            no_agent=True,
            profile="stxp-linear-ops",
            reason="refresh Linear snapshot and side-effect-free dispatch dry-run",
        ),
        CronJobSpec(
            name="stxp-review-and-slack-digest-tick",
            schedule="15 9,13,17 * * 1-6",
            command=(
                f"{python_bin} -m hermes_cli.stxp_scheduler_tick "
                f"--latest-report --reports-dir {reports_arg} "
                f"--out-dir {receipts_arg} --write-receipt --json{reporting_flags}"
            ),
            enabled=enabled,
            no_agent=True,
            profile="stxp-linear-ops",
            reason="scan review queue, plan Slack digest, and record Linear-only fallback if needed",
        ),
        CronJobSpec(
            name="stxp-daily-autonomy-digest",
            schedule="30 18 * * 1-6",
            command=(
                f"{python_bin} -m hermes_cli.stxp_scheduler_tick "
                f"--latest-report --reports-dir {reports_arg} "
                f"--out-dir {receipts_arg} --write-receipt --json{reporting_flags}"
            ),
            enabled=enabled,
            no_agent=True,
            profile="stxp-linear-ops",
            reason="daily global digest after Linear evidence is committed",
        ),
        CronJobSpec(
            name="stxp-controlled-dispatch-gate",
            schedule="0 9,13,17 * * 1-6",
            command=(
                f"{python_bin} -m hermes_cli.main kanban stxp-activation-plan "
                "--reviewer-accepted-controlled-pilot --linear-evidence-reliable --json"
            ),
            enabled=False,
            no_agent=True,
            profile="stxp-linear-ops",
            reason="global worker dispatch remains disabled until Diego approves activation",
        ),
    )


def _runtime_dir_arg(value: Optional[Path], leaf: str) -> str:
    if value is not None:
        return shlex.quote(str(value.expanduser()))
    return f'"${{HERMES_HOME:-$HOME/.hermes}}/stxp-execution-os/{leaf}"'


def _stable_repo_root(repo_root: Path) -> Path:
    candidate = Path.home() / ".hermes" / "hermes-agent"
    required_modules = (
        candidate / "hermes_cli" / "stxp_linear_snapshot.py",
        candidate / "hermes_cli" / "stxp_scheduler_tick.py",
    )
    if candidate.exists() and all(path.exists() for path in required_modules):
        return candidate
    return repo_root.expanduser()


def _python_invocation(repo_root: Path) -> str:
    stable_root = _stable_repo_root(repo_root)
    repo = str(stable_root)
    python = str(_stable_python(stable_root))
    return (
        f'HERMES_REPO_ROOT="${{HERMES_REPO_ROOT:-{repo}}}"; '
        'export PYTHONPATH="$HERMES_REPO_ROOT${PYTHONPATH:+:$PYTHONPATH}"; '
        f'"${{HERMES_PYTHON:-{python}}}"'
    )


def _stable_python(stable_root: Path) -> Path:
    for candidate in (
        stable_root / ".venv" / "bin" / "python",
        stable_root / ".venv" / "bin" / "python3",
        stable_root / "venv" / "bin" / "python",
        stable_root / "venv" / "bin" / "python3",
    ):
        if candidate.exists():
            return candidate
    return Path(sys.executable)


def _report_summary(report: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    if not report:
        return {}
    issues = list(report.get("issues") or [])
    readiness_counts: dict[str, int] = {}
    for item in issues:
        label = str(item.get("readiness_label") or "unknown")
        readiness_counts[label] = readiness_counts.get(label, 0) + 1
    return {
        "projects": len(report.get("projects") or []),
        "issues": len(issues),
        "queue": len(report.get("queue") or []),
        "refused": len(report.get("refused") or []),
        "readiness_counts": readiness_counts,
    }


def _activation_policy(config: ActivationConfig) -> DispatchPolicy:
    return DispatchPolicy(
        global_dispatch_enabled=config.global_dispatch_enabled,
        dry_run_only=config.dry_run_only,
        max_concurrent_workers=config.max_concurrent_workers,
        daily_budget_usd=config.daily_budget_usd,
        require_project_map=True,
        require_review_gate=True,
        allow_worker_done_transition=False,
    )


def plan_activation(config: ActivationConfig, *, report: Optional[Mapping[str, Any]] = None) -> ActivationPlan:
    blockers: list[str] = []
    warnings: list[str] = []
    required_human_actions: list[str] = []

    if not config.reviewer_accepted_controlled_pilot:
        blockers.append("controlled-pilot reviewer acceptance missing")
    if not config.linear_evidence_reliable:
        blockers.append("Linear evidence/status reliability not acknowledged")
    if not config.human_approved:
        blockers.append("Diego/human approval missing")
        required_human_actions.append("approve activation from controlled-pilot to global-live")
    if not config.global_dispatch_enabled:
        blockers.append("global dispatch kill switch is off")
    if config.dry_run_only:
        blockers.append("policy is still dry-run-only")
    if config.max_concurrent_workers <= 0:
        blockers.append("max_concurrent_workers must be greater than zero")
    if not config.cron_enabled:
        blockers.append("cron/unattended scheduler activation missing")
        required_human_actions.append("approve creation or resume of Hermes cron jobs")
    if not config.slack_webhook_configured and not config.linear_only_reporting_approved:
        blockers.append("Slack webhook is not configured")
        required_human_actions.append("configure STXP_SLACK_WEBHOOK_URL or approve Linear-only reporting")
    elif not config.slack_webhook_configured and config.linear_only_reporting_approved:
        warnings.append("Slack webhook missing; operating in approved Linear-only reporting mode")
    if config.daily_budget_usd is None or config.daily_budget_usd <= 0:
        blockers.append("daily_budget_usd must be greater than zero")
        required_human_actions.append("set an explicit daily budget before global live")

    policy = _activation_policy(config)
    dry_allowed, dry_reason = policy.allows_dispatch(
        project=config.pilot_projects[0],
        runner="stxp-codex-builder",
        dry_run=True,
    )
    live_allowed, live_reason = policy.allows_dispatch(
        project=config.pilot_projects[0],
        runner="stxp-codex-builder",
        dry_run=False,
    )
    allowed = not blockers and live_allowed
    phase = "global-live" if allowed else "controlled-pilot"
    if not live_allowed and live_reason not in blockers:
        blockers.append(live_reason)

    cron_enabled = allowed and config.cron_enabled
    scheduler = SchedulerPolicy(
        max_concurrent_workers=config.max_concurrent_workers,
        global_dispatch_enabled=allowed,
    )
    return ActivationPlan(
        phase=phase,
        allowed=allowed,
        blockers=tuple(dict.fromkeys(blockers)),
        warnings=tuple(dict.fromkeys(warnings)),
        required_human_actions=tuple(dict.fromkeys(required_human_actions)),
        kill_switch_proof={
            "dry_run_allowed": dry_allowed,
            "dry_run_reason": dry_reason,
            "live_dispatch_allowed": live_allowed,
            "live_dispatch_reason": live_reason,
            "worker_done_transition_allowed": policy.allow_worker_done_transition,
            "review_gate_required": policy.require_review_gate,
        },
        cron_jobs=tuple(
            job.as_dict()
            for job in build_scheduler_cron_jobs(
                enabled=cron_enabled,
                deliver_slack=config.slack_webhook_configured,
            )
        ),
        scheduler_policy=scheduler.as_dict(),
        report_summary=_report_summary(report),
        config=config.as_dict(),
    )


def _flag(name: str, enabled: bool) -> tuple[str, ...]:
    return (name,) if enabled else ()


def _activation_flags(config: ActivationConfig) -> tuple[str, ...]:
    flags: list[str] = []
    flags.extend(_flag("--human-approved", config.human_approved))
    flags.extend(_flag("--reviewer-accepted-controlled-pilot", config.reviewer_accepted_controlled_pilot))
    flags.extend(_flag("--linear-evidence-reliable", config.linear_evidence_reliable))
    flags.extend(_flag("--global-dispatch-enabled", config.global_dispatch_enabled))
    flags.extend(_flag("--allow-live-dispatch", not config.dry_run_only))
    flags.extend(_flag("--cron-enabled", config.cron_enabled))
    flags.extend(_flag("--slack-webhook-configured", config.slack_webhook_configured))
    flags.extend(_flag("--linear-only-reporting-approved", config.linear_only_reporting_approved))
    flags.append(f"--max-concurrent-workers {config.max_concurrent_workers}")
    if config.daily_budget_usd is not None:
        flags.append(f"--daily-budget-usd {config.daily_budget_usd:g}")
    return tuple(flags)


def _approval_command_flags(config: ActivationConfig) -> tuple[str, ...]:
    max_workers = config.max_concurrent_workers if config.max_concurrent_workers > 0 else 2
    daily_budget = config.daily_budget_usd if config.daily_budget_usd and config.daily_budget_usd > 0 else 25.0
    reporting_flag = "--slack-webhook-configured" if config.slack_webhook_configured else "--linear-only-reporting-approved"
    return (
        "--human-approved",
        "--reviewer-accepted-controlled-pilot",
        "--linear-evidence-reliable",
        "--global-dispatch-enabled",
        "--allow-live-dispatch",
        "--cron-enabled",
        reporting_flag,
        f"--max-concurrent-workers {max_workers}",
        f"--daily-budget-usd {daily_budget:g}",
    )


def _report_truth(report: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    if not report:
        return {"projects": 0, "issues": 0, "queue": 0, "refused": 0}
    return _report_summary(report)


def _slack_route_truth(report: Optional[Mapping[str, Any]]) -> dict[str, int]:
    if not report:
        return {"routes": 0, "configured": 0, "missing": 0}
    routes = plan_project_channel_routes(report)
    configured = sum(1 for route in routes if route.get("configured"))
    return {
        "routes": len(routes),
        "configured": configured,
        "missing": len(routes) - configured,
    }


def build_activation_request(
    config: ActivationConfig,
    *,
    report: Optional[Mapping[str, Any]] = None,
    master_issue: str = DEFAULT_MASTER_ISSUE,
    blocker_issue: str = DEFAULT_ACTIVATION_BLOCKER_ISSUE,
) -> ActivationRequest:
    """Build the human approval packet without mutating Linear, Slack or cron."""

    plan = plan_activation(config, report=report)
    command_flags = " ".join(_activation_flags(config))
    display_flags = command_flags or "<no approval flags set>"
    approval_flags = " ".join(_approval_command_flags(config))
    current_truth = {
        "phase": plan.phase,
        "allowed": plan.allowed,
        "blockers": plan.blockers,
        "warnings": plan.warnings,
        "report": _report_truth(report),
        "slack_channel_routes": _slack_route_truth(report),
        "current_flags": display_flags,
        "required_approval_flags": approval_flags,
    }
    slack_routes = current_truth["slack_channel_routes"]
    current_command = "uv run python -m hermes_cli.main kanban stxp-activation-plan"
    if command_flags:
        current_command = f"{current_command} {command_flags}"
    guarded_commands = (
        f"{current_command} --json",
        "uv run python -m hermes_cli.main kanban stxp-activation-plan "
        f"{approval_flags} --json",
        "uv run python scripts/stxp_cron_install.py "
        f"{approval_flags} --apply-scripts --apply-cron --write-receipt --json",
    )
    return ActivationRequest(
        master_issue=master_issue,
        blocker_issue=blocker_issue,
        title="SitioExpress Global Agent Execution OS activation request",
        decision="Approve or reject promotion from controlled-pilot to global-live.",
        current_truth=current_truth,
        required_decisions=(
            "activation scope: controlled pilot, selected projects, or all STXP",
            "max concurrent workers",
            "daily budget or hard stop threshold",
            "Slack mode: Linear-only, global fallback channel, or per-project channels",
            "Slack webhook secret/runtime path when Slack posting is enabled",
            (
                f"whether {slack_routes['missing']} missing project channel routes "
                "stay fallback-only or get mapped one by one"
            ),
            "approval to create or resume the four Hermes cron wrapper jobs",
            "projects or labels that must remain no-dispatch or automation-paused",
        ),
        guarded_commands=guarded_commands,
        refusal_conditions=(
            "no explicit Diego/human approval",
            "controlled pilot has not been reviewer accepted",
            "Linear evidence/status reliability has not been acknowledged",
            "max_concurrent_workers is zero or unset",
            "Slack is requested but webhook/channel configuration is invalid",
            "cron apply is requested before activation is allowed",
            "review gate is disabled or worker Done transitions become possible",
        ),
        post_approval_checks=(
            "rerun stxp-activation-plan and confirm phase=global-live and allowed=true",
            "rerun stxp-cron-install with --apply-cron and capture a fresh receipt",
            "rerun stxp-scheduler-tick and confirm Slack fallback or delivery truth",
            "rerun stxp-completion-audit and confirm outcome=complete",
            "post linear-review evidence before moving any implementation ticket",
        ),
        activation_plan=plan.as_dict(),
    )


def render_activation_request_markdown(request: ActivationRequest) -> str:
    truth = request.current_truth
    report = truth.get("report") or {}
    lines = [
        f"# {request.title}",
        "",
        f"Master issue: {request.master_issue}",
        f"Activation blocker: {request.blocker_issue}",
        "",
        f"Decision: {request.decision}",
        "",
        "## Current Truth",
        "",
        f"- phase: `{truth.get('phase')}`",
        f"- allowed: `{str(truth.get('allowed')).lower()}`",
        f"- projects: `{report.get('projects', 0)}`",
        f"- issues: `{report.get('issues', 0)}`",
        f"- queue: `{report.get('queue', 0)}`",
        f"- refused: `{report.get('refused', 0)}`",
        f"- Slack channel routes: `{(truth.get('slack_channel_routes') or {}).get('routes', 0)}`",
        f"- configured Slack routes: `{(truth.get('slack_channel_routes') or {}).get('configured', 0)}`",
        f"- missing Slack routes: `{(truth.get('slack_channel_routes') or {}).get('missing', 0)}`",
        f"- current flags: `{truth.get('current_flags')}`",
        "",
        "## Blockers",
        "",
    ]
    blockers = tuple(truth.get("blockers") or ())
    lines.extend(f"- {blocker}" for blocker in blockers) if blockers else lines.append("- none")
    warnings = tuple(truth.get("warnings") or ())
    if warnings:
        lines.extend(("", "## Warnings", ""))
        lines.extend(f"- {warning}" for warning in warnings)
    lines.extend(("", "## Required Decisions", ""))
    lines.extend(f"- {item}" for item in request.required_decisions)
    lines.extend(("", "## Guarded Commands", ""))
    lines.extend(f"```bash\n{command}\n```" for command in request.guarded_commands)
    lines.extend(("", "## Refusal Conditions", ""))
    lines.extend(f"- {item}" for item in request.refusal_conditions)
    lines.extend(("", "## Post-Approval Checks", ""))
    lines.extend(f"- {item}" for item in request.post_approval_checks)
    lines.extend(("", "## Non-Negotiable Gate", ""))
    lines.append("Worker agents end at `In Review`; only reviewer or human approval can move work to `Done`.")
    return "\n".join(lines) + "\n"
