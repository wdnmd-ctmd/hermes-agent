"""SitioExpress global agent execution OS contract.

This module is intentionally policy-only.  It gives the Hermes/Linear
orchestrator one typed place for the STXP workflow contract before any live
Linear or repo mutation happens.
"""

from __future__ import annotations

from dataclasses import dataclass, asdict
import shlex
from typing import Any, Iterable, Optional


TEAM_KEY = "STXP"
TEAM_NAME = "SitioExpress"
MASTER_ISSUE = "STXP-304"
MASTER_DOCUMENT_SLUG = "plan-sitioexpress-global-agent-execution-os-732e6d6ae364"

REQUIRED_WORKFLOW_STATES: tuple[str, ...] = (
    "Backlog",
    "Todo",
    "In Progress",
    "Blocked",
    "In Review",
    "Done",
    "Canceled",
    "Duplicate",
)

BLOCKED_FALLBACK_LABELS: tuple[str, ...] = (
    "blocked",
    "blocked-on-human",
    "blocked-on-client",
    "waiting-on-client",
)

CURRENT_VERIFIED_WORKFLOW_STATES: tuple[str, ...] = (
    "Backlog",
    "Todo",
    "In Progress",
    "Blocked",
    "In Review",
    "Done",
    "Canceled",
    "Duplicate",
)

CURRENT_VERIFIED_CORE_LABELS: tuple[str, ...] = (
    "bot:linear-ops",
    "bot:scrum-master",
    "bot:codex-builder",
    "bot:product-builder",
    "bot:research-scout",
    "bot:browser-qa",
    "bot:reviewer",
    "bot:slack-reporter",
    "blocked",
    "blocked-on-human",
    "blocked-on-client",
    "waiting-on-client",
    "needs-review",
    "ready:auto-dispatch",
    "ready:needs-human",
    "ready:needs-scrum",
    "ready:needs-project-map",
    "ready:research-first",
    "ready:review-only",
    "dispatch:queued",
    "dispatch:running",
    "dispatch:failed",
    "dispatch:paused",
    "automation-paused",
    "no-dispatch",
    "no-autotransition",
    "no-autocomment",
    "review:approved-by-agent",
    "review:changes-requested",
    "review:human-required",
    "risk:production",
    "risk:client-facing",
    "risk:data-migration",
    "risk:credentialed-action",
    "scrum-audited:done-verified",
    "scrum-audited:done-needs-evidence",
    "scrum-audited:terminal",
    "scrum-audited:duplicate-pair",
    "scrum-audited:obsolete-shipped",
    "scrum-audited:needs-review",
    "scrum-audited:clean",
)

DEFAULT_SWARM_GOAL = (
    "Apply the SitioExpress global agent execution OS safely: classify STXP "
    "readiness, prove blocked/review gates, produce implementation receipts, "
    "and leave worker output in In Review for independent approval."
)


@dataclass(frozen=True)
class LabelSpec:
    name: str
    color: str
    description: str


REQUIRED_LABELS: tuple[LabelSpec, ...] = (
    LabelSpec("bot:linear-ops", "#6366F1", "Kanban/Linear hygiene, dispatch routing, status evidence"),
    LabelSpec("bot:scrum-master", "#9CA3AF", "Ticket shaping, AC/DoD/INVEST and blocker relations"),
    LabelSpec("bot:codex-builder", "#7C3AED", "Backend, tests, migrations, repo surgery and scripts"),
    LabelSpec("bot:product-builder", "#3B82F6", "Client-facing frontend/product implementation"),
    LabelSpec("bot:research-scout", "#0EA5E9", "Research-first lane for current-market, vendor, API and docs work"),
    LabelSpec("bot:browser-qa", "#06B6D4", "Browser QA, screenshots, responsive checks and rendered verification"),
    LabelSpec("bot:reviewer", "#10B981", "Independent Linear review gate and Done approval lane"),
    LabelSpec("bot:slack-reporter", "#84CC16", "Slack digest/reporting mirror after Linear evidence succeeds"),
    LabelSpec("blocked", "#EB5757", "Blocked work requiring explicit unblock action"),
    LabelSpec("blocked-on-human", "#F97316", "Human action required: credentials, 2FA, payment, decision, or approval"),
    LabelSpec("blocked-on-client", "#F2994A", "Client action required: asset, copy, domain, business approval, or meeting"),
    LabelSpec("waiting-on-client", "#F2994A", "Waiting on client answer, asset, domain, copy, or approval"),
    LabelSpec("needs-review", "#F59E0B", "Ambiguous item requiring owner/reviewer attention"),
    LabelSpec("ready:auto-dispatch", "#10B981", "Issue is ready for bounded agent dispatch"),
    LabelSpec("ready:needs-human", "#F97316", "Issue needs a human decision or external action before dispatch"),
    LabelSpec("ready:needs-scrum", "#9CA3AF", "Issue must be reshaped before dispatch"),
    LabelSpec("ready:needs-project-map", "#EF4444", "Project/repo/runtime ownership is missing or ambiguous"),
    LabelSpec("ready:research-first", "#0EA5E9", "Research lane must run before implementation"),
    LabelSpec("ready:review-only", "#A855F7", "Implementation evidence exists; reviewer gate is next"),
    LabelSpec("dispatch:queued", "#6366F1", "Dispatcher has selected the issue but not started a worker"),
    LabelSpec("dispatch:running", "#3B82F6", "Worker is currently executing"),
    LabelSpec("dispatch:failed", "#EF4444", "Last dispatch attempt failed"),
    LabelSpec("dispatch:paused", "#6B7280", "Dispatch is paused by kill switch or policy"),
    LabelSpec("automation-paused", "#6B7280", "No automated action should run on this issue/project"),
    LabelSpec("no-dispatch", "#6B7280", "Do not dispatch workers"),
    LabelSpec("no-autotransition", "#6B7280", "Do not automatically transition status"),
    LabelSpec("no-autocomment", "#6B7280", "Do not post automated comments"),
    LabelSpec("review:approved-by-agent", "#10B981", "Reviewer agent approved the issue"),
    LabelSpec("review:changes-requested", "#F59E0B", "Reviewer requested concrete changes"),
    LabelSpec("review:human-required", "#F97316", "Reviewer escalated to human"),
    LabelSpec("risk:production", "#EF4444", "Touches production runtime, deploys, data, or irreversible behavior"),
    LabelSpec("risk:client-facing", "#EC4899", "Client-visible UI, copy, notification, or demo surface"),
    LabelSpec("risk:data-migration", "#7C3AED", "Database schema/data migration risk"),
    LabelSpec("risk:credentialed-action", "#F97316", "Requires credentials, account actions, portal access, 2FA, or secrets"),
    LabelSpec("scrum-audited:done-verified", "#6B7280", "Done ticket verified by PR/commit evidence"),
    LabelSpec("scrum-audited:done-needs-evidence", "#9CA3AF", "Done ticket lacks evidence and needs human confirmation"),
    LabelSpec("scrum-audited:terminal", "#4B5563", "Canceled/Duplicate audited and skipped"),
    LabelSpec("scrum-audited:duplicate-pair", "#94A3B8", "Potential duplicate pair has been audited"),
    LabelSpec("scrum-audited:obsolete-shipped", "#A1A1AA", "Backlog item appears already shipped"),
    LabelSpec("scrum-audited:needs-review", "#71717A", "Audit found edge case requiring human/reviewer attention"),
    LabelSpec("scrum-audited:clean", "#D4D4D8", "Issue passed audit cleanly for current cycle"),
)


@dataclass(frozen=True)
class ViewSpec:
    name: str
    purpose: str
    filter_hint: str


GLOBAL_VIEWS: tuple[ViewSpec, ...] = (
    ViewSpec(
        "Agent Dispatch Queue",
        "Bounded worker queue for issues ready to run.",
        "team=STXP state=Todo label=ready:auto-dispatch sort=priority,dueDate",
    ),
    ViewSpec(
        "Blocked",
        "Everything Diego needs to unblock across the whole team.",
        "team=STXP state=Blocked OR labels in blocked,blocked-on-human,blocked-on-client,waiting-on-client",
    ),
    ViewSpec(
        "Needs Diego",
        "Human decisions, credentials, approvals, and ambiguous review calls.",
        "team=STXP labels in blocked-on-human,needs-review,ready:needs-human,review:human-required",
    ),
    ViewSpec(
        "Review Queue",
        "Work that agents finished but cannot mark Done themselves.",
        "team=STXP state=In Review sort=updatedAtAsc",
    ),
    ViewSpec(
        "Stale In Progress",
        "Potentially abandoned work that needs recovery or re-dispatch.",
        "team=STXP state=In Progress updatedBefore=-P7D",
    ),
    ViewSpec(
        "Transcript-derived Intake",
        "Meeting-created issues that still need readiness classification.",
        "team=STXP label=transcript-derived missing readiness label",
    ),
    ViewSpec(
        "Agent Runs Today",
        "Cards touched by the army today.",
        "team=STXP updatedAfter=today labels match bot:* OR army-*",
    ),
)


@dataclass(frozen=True)
class DispatchPolicy:
    """Phase-0 safe defaults for global dispatch."""

    global_dispatch_enabled: bool = False
    dry_run_only: bool = True
    max_concurrent_workers: int = 0
    daily_budget_usd: Optional[float] = None
    require_project_map: bool = True
    require_review_gate: bool = True
    allow_worker_done_transition: bool = False
    paused_projects: tuple[str, ...] = ()
    paused_runners: tuple[str, ...] = ()

    def allows_dispatch(self, *, project: str, runner: str, dry_run: bool) -> tuple[bool, str]:
        if dry_run:
            return True, "dry-run is always allowed"
        if not self.global_dispatch_enabled:
            return False, "global dispatch kill switch is off"
        if self.dry_run_only:
            return False, "policy is dry-run-only"
        if self.max_concurrent_workers <= 0:
            return False, "max_concurrent_workers is zero"
        if project in self.paused_projects:
            return False, f"project {project!r} is paused"
        if runner in self.paused_runners:
            return False, f"runner {runner!r} is paused"
        if self.allow_worker_done_transition:
            return False, "unsafe policy: workers may transition to Done"
        if not self.require_review_gate:
            return False, "unsafe policy: review gate disabled"
        return True, "dispatch allowed"


SAFE_PHASE0_POLICY = DispatchPolicy()


@dataclass(frozen=True)
class AgentSoulSpec:
    profile: str
    label: str
    color: str
    lane: str
    mission: str
    model_policy: str
    skills: tuple[str, ...]
    may_implement: bool
    may_review: bool
    may_transition_done: bool
    forbidden: tuple[str, ...]

    def soul_markdown(self) -> str:
        forbidden = "\n".join(f"- {item}" for item in self.forbidden)
        skills = ", ".join(self.skills) if self.skills else "none"
        return (
            f"# {self.profile}\n\n"
            f"Label: `{self.label}`\n"
            f"Lane: {self.lane}\n"
            f"Mission: {self.mission}\n"
            f"Model policy: {self.model_policy}\n"
            f"Skills: {skills}\n\n"
            "## Linear authority\n"
            f"- May implement: {str(self.may_implement).lower()}\n"
            f"- May review: {str(self.may_review).lower()}\n"
            f"- May transition to Done: {str(self.may_transition_done).lower()}\n\n"
            "## Forbidden\n"
            f"{forbidden}\n"
        )


ARMY_SOULS: tuple[AgentSoulSpec, ...] = (
    AgentSoulSpec(
        profile="stxp-linear-ops",
        label="bot:linear-ops",
        color="#6366F1",
        lane="control-plane",
        mission="Keep STXP Linear truthful: classify, route, block, comment evidence, and coordinate reviews.",
        model_policy="gpt-5.5 for planning/reconciliation; gpt-5.4 for mechanical sweeps.",
        skills=("linear-ops", "scrum-master"),
        may_implement=False,
        may_review=False,
        may_transition_done=False,
        forbidden=("closing worker output as Done", "bypassing reviewer evidence", "mutating code directly"),
    ),
    AgentSoulSpec(
        profile="stxp-scrum-master",
        label="bot:scrum-master",
        color="#9CA3AF",
        lane="ticket-quality",
        mission="Turn vague meeting output into INVEST issues with AC, DoD, out-of-scope and blockers.",
        model_policy="gpt-5.5 for issue shaping; gpt-5.4 for bulk normalization.",
        skills=("scrum-master", "linear-ops"),
        may_implement=False,
        may_review=False,
        may_transition_done=False,
        forbidden=("dispatching unclear work", "inventing project ownership", "marking implementation complete"),
    ),
    AgentSoulSpec(
        profile="stxp-codex-builder",
        label="bot:codex-builder",
        color="#7C3AED",
        lane="backend-tests-data",
        mission="Implement bounded repo work with branches/worktrees, tests, and exact evidence comments.",
        model_policy="Codex/gpt-5.5 for complex repo work; gpt-5.4 for mechanical patches.",
        skills=("codex", "test-driven-development"),
        may_implement=True,
        may_review=False,
        may_transition_done=False,
        forbidden=("editing dirty user work", "messaging customers", "moving own issue to Done"),
    ),
    AgentSoulSpec(
        profile="stxp-product-builder",
        label="bot:product-builder",
        color="#3B82F6",
        lane="frontend-product-polish",
        mission="Build client-facing product/UI work with screenshots, copy judgment, and responsive QA.",
        model_policy="Claude Sonnet for product/UI; Opus for high-stakes client-facing judgment.",
        skills=("claude-code", "frontend-design", "browser-qa"),
        may_implement=True,
        may_review=False,
        may_transition_done=False,
        forbidden=("shipping unverified UI", "skipping screenshots", "moving own issue to Done"),
    ),
    AgentSoulSpec(
        profile="stxp-research-scout",
        label="bot:research-scout",
        color="#0EA5E9",
        lane="research",
        mission="Answer current-market, product, vendor, API, and competitive questions before builders act.",
        model_policy="x_search/Grok for current web context; gpt-5.5 for synthesis.",
        skills=("x_search", "research"),
        may_implement=False,
        may_review=False,
        may_transition_done=False,
        forbidden=("treating research as implementation", "using unsourced claims for high-risk decisions"),
    ),
    AgentSoulSpec(
        profile="stxp-browser-qa",
        label="bot:browser-qa",
        color="#06B6D4",
        lane="qa-verification",
        mission="Verify rendered behavior with browser checks, screenshots, mobile/desktop coverage and artifacts.",
        model_policy="browser QA runner plus gpt-5.4 summarization; escalate visual judgment to Opus/Sonnet.",
        skills=("browse", "qa", "screenshot-reporter"),
        may_implement=False,
        may_review=True,
        may_transition_done=False,
        forbidden=("approving without artifacts", "changing product code during review"),
    ),
    AgentSoulSpec(
        profile="stxp-reviewer",
        label="bot:reviewer",
        color="#10B981",
        lane="linear-review",
        mission="Independently verify worker evidence against AC/DoD and approve, reject, or escalate.",
        model_policy="Opus for high-risk review; gpt-5.5 for normal code/product review.",
        skills=("linear-review", "requesting-code-review"),
        may_implement=False,
        may_review=True,
        may_transition_done=True,
        forbidden=("silently fixing worker bugs", "approving missing evidence", "reviewing own implementation"),
    ),
    AgentSoulSpec(
        profile="stxp-slack-reporter",
        label="bot:slack-reporter",
        color="#84CC16",
        lane="visibility",
        mission="Mirror Linear progress into Slack digests and issue threads after Linear writes succeed.",
        model_policy="gpt-5.4-mini for routine digests; gpt-5.4 for escalations.",
        skills=("linear-ops", "slack"),
        may_implement=False,
        may_review=False,
        may_transition_done=False,
        forbidden=("using Slack as source of truth", "posting secrets", "notifying customers directly"),
    ),
)


def _names(values: Iterable[str]) -> set[str]:
    return {str(v).strip() for v in values if str(v).strip()}


def evaluate_workspace_contract(
    *,
    workflow_states: Iterable[str],
    labels: Iterable[str],
) -> dict[str, Any]:
    """Compare live Linear STXP shape against the execution OS contract."""

    state_names = _names(workflow_states)
    label_names = _names(labels)
    required_label_names = {spec.name for spec in REQUIRED_LABELS}
    missing_states = [state for state in REQUIRED_WORKFLOW_STATES if state not in state_names]
    missing_labels = [name for name in sorted(required_label_names) if name not in label_names]
    blocked_state_present = "Blocked" in state_names
    missing_blocked_fallback_labels = [
        name for name in BLOCKED_FALLBACK_LABELS if name not in label_names
    ]
    fallback_ready = not missing_blocked_fallback_labels

    return {
        "team": TEAM_KEY,
        "team_name": TEAM_NAME,
        "master_issue": MASTER_ISSUE,
        "master_document_slug": MASTER_DOCUMENT_SLUG,
        "blocked_state_present": blocked_state_present,
        "blocked_fallback_ready": fallback_ready,
        "missing_blocked_fallback_labels": missing_blocked_fallback_labels,
        "missing_states": missing_states,
        "missing_labels": missing_labels,
        "required_views": [asdict(view) for view in GLOBAL_VIEWS],
        "safe_phase0_policy": asdict(SAFE_PHASE0_POLICY),
        "army_souls": [asdict(soul) for soul in ARMY_SOULS],
    }


def required_label_payloads() -> list[dict[str, str]]:
    return [asdict(spec) for spec in REQUIRED_LABELS]


def army_soul_markdown(profile: str) -> str:
    for soul in ARMY_SOULS:
        if soul.profile == profile:
            return soul.soul_markdown()
    raise KeyError(f"unknown STXP army soul profile: {profile}")


def build_army_swarm_workers(selected_profiles: Optional[Iterable[str]] = None):
    """Return Kanban Swarm worker specs for implementer/research/QA lanes.

    Review and synthesis profiles stay separate gates, so this only returns
    worker cards that are allowed to produce handoffs.
    """

    from hermes_cli.kanban_swarm import SwarmWorkerSpec

    selected = set(selected_profiles or [])
    specs = []
    for soul in ARMY_SOULS:
        if selected and soul.profile not in selected:
            continue
        if soul.may_review or soul.may_transition_done:
            continue
        if not (soul.may_implement or soul.lane in {"research", "ticket-quality", "control-plane"}):
            continue
        specs.append(
            SwarmWorkerSpec(
                profile=soul.profile,
                title=f"{soul.lane}: {soul.mission.split('.')[0]}",
                body=soul.soul_markdown(),
                skills=list(soul.skills),
                priority=0,
            )
        )
    return specs


def recommended_swarm_worker_args(selected_profiles: Optional[Iterable[str]] = None) -> list[str]:
    """Return safe ``hermes kanban swarm --worker`` args for the STXP army."""

    args: list[str] = []
    selected = set(selected_profiles or [])
    for soul in ARMY_SOULS:
        if selected and soul.profile not in selected:
            continue
        if soul.may_review or soul.may_transition_done:
            continue
        if not (soul.may_implement or soul.lane in {"research", "ticket-quality", "control-plane"}):
            continue
        title = f"{soul.lane} - {soul.mission.split('.')[0]}".replace(":", " -")
        skills = ",".join(soul.skills)
        value = f"{soul.profile}:{title}"
        if skills:
            value = f"{value}:{skills}"
        args.append(value)
    return args


def recommended_swarm_command(goal: str = DEFAULT_SWARM_GOAL) -> str:
    """Render a dry-run command an operator can inspect before creating tasks."""

    parts = [
        "hermes",
        "kanban",
        "swarm",
        goal,
        "--tenant",
        "stxp",
        "--created-by",
        "stxp-linear-ops",
        "--verifier",
        "stxp-reviewer",
        "--synthesizer",
        "stxp-linear-ops",
        "--idempotency-key",
        "stxp-global-agent-execution-os",
    ]
    for worker_arg in recommended_swarm_worker_args():
        parts.extend(["--worker", worker_arg])
    return " ".join(shlex.quote(part) for part in parts)
