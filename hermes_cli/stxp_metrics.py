"""Rollout and autonomy metrics for the STXP execution OS."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Mapping


PILOT_PROJECTS = ("HERMES", "[ops] Daily Sweep")


@dataclass(frozen=True)
class AutonomyMetrics:
    projects_total: int
    issues_total: int
    queue_total: int
    refused_total: int
    readiness_counts: dict[str, int]
    project_policy_counts: dict[str, int]
    risk_counts: dict[str, int]
    needs_diego_total: int
    review_queue_total: int
    dispatchable_ratio: float

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class RolloutPlan:
    phase: str
    pilot_projects: tuple[str, ...]
    enabled_projects: tuple[str, ...]
    hold_projects: tuple[str, ...]
    reasons: tuple[str, ...]
    metrics: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _count(values: list[str]) -> dict[str, int]:
    out: dict[str, int] = {}
    for value in values:
        out[value] = out.get(value, 0) + 1
    return out


def compute_autonomy_metrics(report: Mapping[str, Any]) -> AutonomyMetrics:
    projects = list(report.get("projects") or [])
    issues = list(report.get("issues") or [])
    queue = list(report.get("queue") or [])
    refused = list(report.get("refused") or [])
    readiness = [str(item.get("readiness_label") or "unknown") for item in issues]
    policies = [str(item.get("policy") or "unknown") for item in projects]
    risks: list[str] = []
    for item in issues:
        risks.extend(str(label) for label in item.get("risk_labels") or [])
    needs_diego = [
        item for item in issues
        if item.get("readiness_label") in {"ready:needs-human", "ready:needs-project-map"}
    ]
    review = [item for item in issues if item.get("readiness_label") == "ready:review-only"]
    ratio = len(queue) / len(issues) if issues else 0.0
    return AutonomyMetrics(
        projects_total=len(projects),
        issues_total=len(issues),
        queue_total=len(queue),
        refused_total=len(refused),
        readiness_counts=_count(readiness),
        project_policy_counts=_count(policies),
        risk_counts=_count(risks),
        needs_diego_total=len(needs_diego),
        review_queue_total=len(review),
        dispatchable_ratio=round(ratio, 4),
    )


def plan_rollout(report: Mapping[str, Any], *, global_dispatch_enabled: bool = False) -> RolloutPlan:
    projects = list(report.get("projects") or [])
    metrics = compute_autonomy_metrics(report)
    hold = tuple(
        sorted(
            p["name"]
            for p in projects
            if p.get("policy") in {"needs-project-map", "blocked", "read-only"}
        )
    )
    hold_set = set(hold)
    enabled = tuple(
        sorted(
            p["name"]
            for p in projects
            if p.get("policy") == "enabled" and p["name"] not in hold_set
        )
    )
    reasons: list[str] = []
    if metrics.project_policy_counts.get("needs-project-map", 0):
        reasons.append("some projects still need repo/runtime mapping")
    if metrics.needs_diego_total:
        reasons.append("some issues still need Diego/client/human action")
    if not global_dispatch_enabled:
        reasons.append("global dispatch kill switch is off")

    if not global_dispatch_enabled:
        phase = "controlled-pilot"
    elif hold:
        phase = "partial-rollout"
    else:
        phase = "global-rollout"

    pilot = tuple(project for project in PILOT_PROJECTS if project in {p.get("name") for p in projects})
    return RolloutPlan(
        phase=phase,
        pilot_projects=pilot or PILOT_PROJECTS,
        enabled_projects=enabled,
        hold_projects=hold,
        reasons=tuple(dict.fromkeys(reasons)),
        metrics=metrics.as_dict(),
    )
