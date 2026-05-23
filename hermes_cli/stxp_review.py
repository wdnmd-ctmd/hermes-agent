"""Reviewer gate and Done approval planning for the STXP execution OS."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Iterable, Literal, Mapping


ReviewDecision = Literal["approve", "request_changes", "block", "cancel", "human_required"]
RiskClass = Literal["standard", "client-facing", "production", "data-migration", "credentialed-action"]
AGENT_DONE_APPROVERS = {"stxp-reviewer"}
HUMAN_REVIEWERS = {"human", "diego", "diego-human", "stxp-human-reviewer"}

RISK_PRIORITY: tuple[tuple[str, RiskClass], ...] = (
    ("risk:credentialed-action", "credentialed-action"),
    ("risk:data-migration", "data-migration"),
    ("risk:production", "production"),
    ("risk:client-facing", "client-facing"),
)

REVIEW_REQUIREMENTS: dict[RiskClass, tuple[str, ...]] = {
    "standard": (
        "read developer evidence",
        "check acceptance criteria",
        "verify tests/build or documented justification",
    ),
    "client-facing": (
        "read developer evidence",
        "check acceptance criteria",
        "verify screenshots or browser evidence",
        "check copy/responsive behavior",
    ),
    "production": (
        "read developer evidence",
        "verify deploy/runtime checks",
        "confirm rollback or blast-radius notes",
    ),
    "data-migration": (
        "read developer evidence",
        "verify migration/rollback evidence",
        "confirm data safety and backup posture",
    ),
    "credentialed-action": (
        "read developer evidence",
        "verify credential boundary",
        "require human approval for account/secret/2FA action",
    ),
}


@dataclass(frozen=True)
class ReviewPlan:
    issue_id: str
    decision: ReviewDecision
    risk_class: RiskClass
    next_state: str
    labels_to_add: tuple[str, ...]
    done_allowed: bool
    human_required: bool
    required_checks: tuple[str, ...]
    reasons: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def risk_class_from_labels(labels: Iterable[str]) -> RiskClass:
    label_set = set(labels)
    for label, risk_class in RISK_PRIORITY:
        if label in label_set:
            return risk_class
    return "standard"


def marker_present(comments: Iterable[str], marker_text: str) -> bool:
    return any(marker_text in (comment or "") for comment in comments)


def evidence_marker(issue_id: str) -> str:
    return f"<!-- linear-review:evidence:{issue_id} -->"


def approval_marker(issue_id: str) -> str:
    return f"<!-- linear-review:approved:{issue_id} -->"


def rejection_marker(issue_id: str) -> str:
    return f"<!-- linear-review:rejected:{issue_id} -->"


def plan_review_gate(
    *,
    issue_id: str,
    implementer: str,
    reviewer: str,
    decision: ReviewDecision,
    risk_labels: Iterable[str] = (),
    comments: Iterable[str] = (),
    independent_verification: bool = False,
    risk_acknowledged: bool = False,
    human_approved: bool = False,
) -> ReviewPlan:
    risk_class = risk_class_from_labels(risk_labels)
    reasons: list[str] = []
    labels: list[str] = []
    evidence_found = marker_present(comments, evidence_marker(issue_id))
    same_actor = bool(implementer and reviewer and implementer == reviewer)
    reviewer_authorized = reviewer in AGENT_DONE_APPROVERS or (human_approved and reviewer in HUMAN_REVIEWERS)

    if same_actor:
        reasons.append("same actor cannot implement and approve")
    if not reviewer_authorized:
        reasons.append("reviewer is not authorized to approve Done")
    if not evidence_found:
        reasons.append("developer evidence marker missing")
    if not independent_verification:
        reasons.append("independent verification missing")

    high_risk = risk_class in {"production", "data-migration", "credentialed-action"}
    human_required = risk_class == "credentialed-action"
    if high_risk and not risk_acknowledged:
        reasons.append(f"{risk_class} risk not acknowledged")
    if human_required and not human_approved:
        reasons.append("credentialed action requires human approval")

    done_allowed = (
        decision == "approve"
        and evidence_found
        and independent_verification
        and not same_actor
        and reviewer_authorized
        and (not high_risk or risk_acknowledged)
        and (not human_required or human_approved)
    )

    if done_allowed:
        next_state = "Done"
        labels.append("review:approved-by-agent")
        reasons.append("review approval gate passed")
    elif decision == "request_changes":
        next_state = "In Progress"
        labels.append("review:changes-requested")
        reasons.append("review requested concrete changes")
    elif decision in {"block", "human_required"} or human_required:
        next_state = "Blocked"
        labels.append("review:human-required")
        reasons.append("review requires human/blocker follow-up")
    elif decision == "cancel":
        next_state = "In Review"
        labels.append("review:human-required")
        reasons.append("cancel requires explicit human approval")
    else:
        next_state = "In Review"
        labels.append("review:changes-requested")

    return ReviewPlan(
        issue_id=issue_id,
        decision=decision,
        risk_class=risk_class,
        next_state=next_state,
        labels_to_add=tuple(dict.fromkeys(labels)),
        done_allowed=done_allowed,
        human_required=(decision in {"block", "human_required", "cancel"} or human_required) and not human_approved,
        required_checks=REVIEW_REQUIREMENTS[risk_class],
        reasons=tuple(dict.fromkeys(reasons)),
    )


def render_review_approval(plan: ReviewPlan, *, reviewer: str, scorecard: Iterable[str]) -> str:
    return "\n".join(
        [
            approval_marker(plan.issue_id),
            "",
            "review approved",
            "",
            "Scorecard:",
            *[f"- {item}" for item in scorecard],
            "",
            f"Reviewer: {reviewer}",
            f"Risk class: {plan.risk_class}",
            "Decision: move to Done.",
        ]
    )


def render_review_rejection(plan: ReviewPlan, *, reviewer: str, blocking_items: Iterable[str]) -> str:
    items = [item for item in blocking_items if item]
    if not items:
        items = list(plan.reasons) or ["review did not pass approval gate"]
    return "\n".join(
        [
            rejection_marker(plan.issue_id),
            "",
            "review rejected",
            "",
            "Blocking items:",
            *[f"- {item}" for item in items],
            "",
            f"Reviewer: {reviewer}",
            f"Risk class: {plan.risk_class}",
            f"Decision: move to {plan.next_state}.",
        ]
    )


def scan_review_queue(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Return issues that are at the reviewer gate from a dispatcher report."""

    items = []
    for issue in report.get("issues") or []:
        if issue.get("readiness_label") != "ready:review-only":
            continue
        items.append(
            {
                "issue_id": issue.get("issue_id"),
                "title": issue.get("title"),
                "project": issue.get("project"),
                "risk_labels": tuple(issue.get("risk_labels") or ()),
                "runner_profile": "stxp-reviewer",
                "priority_score": issue.get("priority_score", 0),
            }
        )
    return sorted(items, key=lambda item: (-(item.get("priority_score") or 0), item.get("issue_id") or ""))
