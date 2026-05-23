"""Slack reporting, scheduler and escalation planning for STXP."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
import re
from typing import Any, Iterable, Mapping, Optional
import unicodedata
import urllib.error
import urllib.request


GLOBAL_SLACK_CHANNEL = "#sitioexpress-agent-ops"
DEFAULT_PROJECT_CHANNEL_PREFIX = "stxp"
SLACK_CHANNEL_RE = re.compile(
    r"#(?=[a-z0-9_-]*[a-z])[a-z0-9][a-z0-9_-]{1,79}\Z",
    re.IGNORECASE,
)
SLACK_ID_RE = re.compile(r"[CG][A-Z0-9]{8,}\Z")


@dataclass(frozen=True)
class SchedulerPolicy:
    intake_cron: str = "*/30 8-20 * * 1-6"
    classifier_cron: str = "*/30 8-20 * * 1-6"
    dispatch_cron: str = "0 9,13,17 * * 1-6"
    review_cron: str = "15 9,13,17 * * 1-6"
    daily_digest_cron: str = "30 18 * * 1-6"
    max_concurrent_workers: int = 0
    global_dispatch_enabled: bool = False
    slack_after_linear_only: bool = True

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class SlackDigestPlan:
    channel: str
    delivery_allowed: bool
    reason: str
    summary: dict[str, int]
    sections: dict[str, list[str]]
    escalations: list[str]
    channel_routes: list[dict[str, Any]]
    scheduler_policy: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class SlackDeliveryResult:
    attempted: bool
    delivered: bool
    fallback_to_linear: bool
    reason: str
    payload: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class SchedulerTick:
    actions: tuple[str, ...]
    digest: dict[str, Any]
    review_queue: list[dict[str, Any]]
    delivery: dict[str, Any]
    policy: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _count(items: Iterable[Mapping[str, Any]], key: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for item in items:
        value = str(item.get(key) or "unknown")
        out[value] = out.get(value, 0) + 1
    return out


def _line(item: Mapping[str, Any]) -> str:
    issue_id = item.get("issue_id") or item.get("identifier") or "unknown"
    title = item.get("title") or ""
    runner = item.get("runner_profile") or "none"
    readiness = item.get("readiness_label") or "unknown"
    return f"{issue_id} [{readiness}] {runner} - {title}".strip()


def _project_name(item: Mapping[str, Any]) -> str:
    return str(item.get("project") or item.get("project_name") or "unassigned")


def _channel_slug(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", value)
    ascii_text = normalized.encode("ascii", "ignore").decode("ascii").lower()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_text).strip("-")
    return slug or "project"


def recommended_project_channel(project_name: str, *, prefix: str = DEFAULT_PROJECT_CHANNEL_PREFIX) -> str:
    return f"#{prefix}-{_channel_slug(project_name)[:48]}".rstrip("-")


def _configured_channel(project: Mapping[str, Any]) -> Optional[str]:
    raw = str(project.get("slack_channel") or "").strip()
    if not raw:
        return None
    if SLACK_ID_RE.fullmatch(raw):
        return raw
    channel = raw if raw.startswith("#") else f"#{raw}"
    if SLACK_CHANNEL_RE.fullmatch(channel):
        return channel.lower()
    return None


def plan_project_channel_routes(
    report: Mapping[str, Any],
    *,
    default_channel: str = GLOBAL_SLACK_CHANNEL,
    channel_prefix: str = DEFAULT_PROJECT_CHANNEL_PREFIX,
) -> list[dict[str, Any]]:
    projects = list(report.get("projects") or [])
    issues = list(report.get("issues") or [])
    queue = list(report.get("queue") or [])
    refused = list(report.get("refused") or [])
    routes: dict[str, dict[str, Any]] = {}

    def ensure(project_name: str, project: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
        route = routes.get(project_name)
        if route:
            return route
        configured = _configured_channel(project or {})
        recommended = recommended_project_channel(project_name, prefix=channel_prefix)
        route = {
            "project": project_name,
            "policy": (project or {}).get("policy"),
            "target_channel": configured or default_channel,
            "configured_channel": configured,
            "recommended_channel": recommended,
            "fallback_channel": default_channel if not configured else None,
            "configured": configured is not None,
            "issue_count": 0,
            "queued": 0,
            "refused": 0,
            "review": 0,
            "reason": "project Slack channel configured" if configured else "missing project Slack channel; use fallback",
        }
        routes[project_name] = route
        return route

    for project in projects:
        ensure(str(project.get("name") or "unassigned"), project)
    for issue in issues:
        route = ensure(_project_name(issue))
        route["issue_count"] += 1
        if issue.get("readiness_label") == "ready:review-only":
            route["review"] += 1
    for item in queue:
        ensure(_project_name(item))["queued"] += 1
    for item in refused:
        ensure(_project_name(item))["refused"] += 1

    return sorted(
        routes.values(),
        key=lambda item: (
            not bool(item["configured"]),
            -int(item["queued"]),
            -int(item["review"]),
            str(item["project"]).lower(),
        ),
    )


def plan_slack_digest(
    report: Mapping[str, Any],
    *,
    linear_evidence_committed: bool,
    channel: str = GLOBAL_SLACK_CHANNEL,
    channel_prefix: str = DEFAULT_PROJECT_CHANNEL_PREFIX,
    scheduler_policy: SchedulerPolicy = SchedulerPolicy(),
) -> SlackDigestPlan:
    queue = list(report.get("queue") or [])
    refused = list(report.get("refused") or [])
    issues = list(report.get("issues") or [])
    readiness_counts = _count(issues, "readiness_label")
    reason = "Linear evidence committed; Slack can mirror state"
    if scheduler_policy.slack_after_linear_only and not linear_evidence_committed:
        reason = "Slack blocked until Linear evidence comment/status succeeds"

    sections = {
        "queued": [_line(item) for item in queue[:10]],
        "needs_diego": [
            _line(item)
            for item in refused
            if item.get("readiness_label") in {"ready:needs-human", "ready:needs-project-map"}
        ][:10],
        "review": [_line(item) for item in queue if item.get("readiness_label") == "ready:review-only"][:10],
        "blocked": [_line(item) for item in refused if "blocked" in " ".join(item.get("reasons") or [])][:10],
    }
    escalations = build_escalations(issues)
    channel_routes = plan_project_channel_routes(
        report,
        default_channel=channel,
        channel_prefix=channel_prefix,
    )
    configured_routes = sum(1 for route in channel_routes if route["configured"])
    return SlackDigestPlan(
        channel=channel,
        delivery_allowed=linear_evidence_committed or not scheduler_policy.slack_after_linear_only,
        reason=reason,
        summary={
            "projects": len(report.get("projects") or []),
            "issues": len(issues),
            "queued": len(queue),
            "refused": len(refused),
            "channel_routes": len(channel_routes),
            "channel_routes_configured": configured_routes,
            "channel_routes_missing": len(channel_routes) - configured_routes,
            **{f"readiness:{key}": value for key, value in sorted(readiness_counts.items())},
        },
        sections=sections,
        escalations=escalations,
        channel_routes=channel_routes,
        scheduler_policy=scheduler_policy.as_dict(),
    )


def _parse_time(value: Any) -> Optional[datetime]:
    if not value:
        return None
    try:
        text = str(value).replace("Z", "+00:00")
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _age_hours(updated_at: Any, *, now: datetime) -> Optional[float]:
    parsed = _parse_time(updated_at)
    if not parsed:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return (now - parsed.astimezone(timezone.utc)).total_seconds() / 3600


def build_escalations(issues: Iterable[Mapping[str, Any]], *, now: Optional[datetime] = None) -> list[str]:
    now = now or datetime.now(timezone.utc)
    out: list[str] = []
    for item in issues:
        age = _age_hours(item.get("updatedAt") or item.get("updated_at"), now=now)
        if age is None:
            continue
        readiness = item.get("readiness_label") or ""
        issue_id = item.get("issue_id") or item.get("identifier") or "unknown"
        if readiness in {"ready:needs-human", "ready:needs-project-map"} and age >= 24:
            out.append(f"{issue_id}: blocked/needs Diego for {int(age)}h")
        if readiness == "ready:review-only" and age >= 48:
            out.append(f"{issue_id}: review waiting {int(age)}h")
        if readiness == "dispatch:failed" and age >= 12:
            out.append(f"{issue_id}: repeated/old failure needs recovery")
    return out


def _escape_mrkdwn(value: Any) -> str:
    return str(value).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def render_slack_payload(plan: SlackDigestPlan) -> dict[str, Any]:
    text = (
        f"STXP digest: {plan.summary['queued']} queued, "
        f"{plan.summary['refused']} gated, {len(plan.escalations)} escalations"
    )
    blocks = [
        {"type": "section", "text": {"type": "mrkdwn", "text": f"*{text}*"}},
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": f"Reason: {plan.reason}\nChannel: {plan.channel}",
            },
        },
    ]
    for name in ("queued", "needs_diego", "review", "blocked"):
        values = plan.sections.get(name) or []
        if not values:
            continue
        body = "\n".join(f"- {_escape_mrkdwn(item)}" for item in values[:5])
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": f"*{name}*\n{body}"}})
    route_lines = []
    for route in plan.channel_routes[:5]:
        target = route["configured_channel"] or route["fallback_channel"]
        suffix = "configured" if route["configured"] else f"missing -> recommend {route['recommended_channel']}"
        route_lines.append(
            f"- {_escape_mrkdwn(route['project'])}: {_escape_mrkdwn(target)} "
            f"({_escape_mrkdwn(suffix)}; q={route['queued']} r={route['review']})"
        )
    if route_lines:
        blocks.append(
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": "*channel_routing*\n" + "\n".join(route_lines)},
            }
        )
    if plan.escalations:
        body = "\n".join(f"- {_escape_mrkdwn(item)}" for item in plan.escalations[:5])
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": f"*escalations*\n{body}"}})
    return {"text": text, "blocks": blocks}


def deliver_slack_digest(plan: SlackDigestPlan, *, webhook_url: Optional[str] = None) -> SlackDeliveryResult:
    payload = render_slack_payload(plan)
    if not plan.delivery_allowed:
        return SlackDeliveryResult(
            attempted=False,
            delivered=False,
            fallback_to_linear=True,
            reason=plan.reason,
            payload=payload,
        )
    if not webhook_url:
        return SlackDeliveryResult(
            attempted=False,
            delivered=False,
            fallback_to_linear=True,
            reason="missing Slack webhook; keep Linear-only evidence",
            payload=payload,
        )
    try:
        request = urllib.request.Request(
            webhook_url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=20) as response:
            delivered = 200 <= response.status < 300
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        return SlackDeliveryResult(
            attempted=True,
            delivered=False,
            fallback_to_linear=True,
            reason=f"Slack delivery failed: {exc}",
            payload=payload,
        )
    return SlackDeliveryResult(
        attempted=True,
        delivered=delivered,
        fallback_to_linear=not delivered,
        reason="Slack delivery succeeded" if delivered else "Slack returned non-2xx",
        payload=payload,
    )


def run_scheduler_tick(
    report: Mapping[str, Any],
    *,
    linear_evidence_committed: bool,
    channel: str = GLOBAL_SLACK_CHANNEL,
    channel_prefix: str = DEFAULT_PROJECT_CHANNEL_PREFIX,
    webhook_url: Optional[str] = None,
    policy: SchedulerPolicy = SchedulerPolicy(),
) -> SchedulerTick:
    """Run one bounded planning tick without mutating cron or Linear."""

    from hermes_cli.stxp_review import scan_review_queue

    digest = plan_slack_digest(
        report,
        linear_evidence_committed=linear_evidence_committed,
        channel=channel,
        channel_prefix=channel_prefix,
        scheduler_policy=policy,
    )
    delivery = deliver_slack_digest(digest, webhook_url=webhook_url)
    actions = [
        "classifier_snapshot_loaded",
        "dispatch_dry_run_loaded",
        "review_queue_scanned",
        "slack_digest_planned",
    ]
    if delivery.delivered:
        actions.append("slack_digest_delivered")
    elif delivery.fallback_to_linear:
        actions.append("linear_only_fallback")
    return SchedulerTick(
        actions=tuple(actions),
        digest=digest.as_dict(),
        review_queue=scan_review_queue(report),
        delivery=delivery.as_dict(),
        policy=policy.as_dict(),
    )
