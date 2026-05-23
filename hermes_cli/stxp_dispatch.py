"""Dry-run routing and dispatch policy for the STXP execution OS.

This module stays side-effect free: it classifies Linear snapshots and proposes
agent work, but it never mutates Linear, repos, Slack, or runtime state.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date, datetime, timezone
import re
from typing import Any, Iterable, Mapping, Optional

from hermes_cli import stxp_execution_os as stxp


PROJECT_POLICY_ENABLED = "enabled"
PROJECT_POLICY_READ_ONLY = "read-only"
PROJECT_POLICY_BLOCKED = "blocked"
PROJECT_POLICY_NO_CODE = "no-code"
PROJECT_POLICY_NEEDS_MAP = "needs-project-map"

READINESS_AUTO = "ready:auto-dispatch"
READINESS_HUMAN = "ready:needs-human"
READINESS_SCRUM = "ready:needs-scrum"
READINESS_PROJECT_MAP = "ready:needs-project-map"
READINESS_RESEARCH = "ready:research-first"
READINESS_REVIEW_ONLY = "ready:review-only"
READINESS_DISPATCH_FAILED = "dispatch:failed"

TERMINAL_STATUS_TYPES = {"completed", "canceled", "duplicate"}
TERMINAL_STATUS_NAMES = {"done", "completed", "canceled", "cancelled", "duplicate"}
ACTIVE_STATUS_NAMES = {"in progress", "started", "active"}
BLOCKED_STATUS_NAMES = {"blocked"}
IN_REVIEW_STATUS_NAMES = {"in review"}
IN_PROGRESS_STATUS_NAMES = {"in progress"}
KILL_SWITCH_LABELS = {"automation-paused", "no-dispatch", "no-autotransition", "no-autocomment"}
DISPATCH_IN_FLIGHT_LABELS = {"dispatch:queued", "dispatch:running", "dispatch:paused"}
BLOCKER_LABELS = set(stxp.BLOCKED_FALLBACK_LABELS) | {"needs-review"}
PROJECT_BLOCKER_RE = re.compile(
    r"\b(blocked|paused)\b|\bon\s+hold\b|\ben\s+pausa\b|\bpausad[oa]\b|\bbloquead[oa]\b",
    re.IGNORECASE,
)

HUMAN_BLOCKER_RE = re.compile(
    r"\b(2fa|captcha|credential|credentials|secret|password|payment|pago|"
    r"registrar|keychain)\b|"
    r"\b(waiting on|blocked on)\s+(client|customer|human|diego)\b|"
    r"\b(client|customer|human)\s+approval\b|"
    r"\baprobaci[oó]n\s+(humana|de cliente|del cliente)\b|"
    r"\bfalta\s+(credencial|aprobaci[oó]n|2fa|pago)\b",
    re.IGNORECASE,
)
RESEARCH_RE = re.compile(
    r"\b(research|investigar|benchmark|market|competitor|vendor|pricing|"
    r"api docs|documentaci[oó]n)\b|"
    r"\b(web research|web search|buscar en web|investigar en web)\b",
    re.IGNORECASE,
)
FRONTEND_RE = re.compile(
    r"\b(frontend|ui|ux|copy|landing|hero|responsive|mobile|css|design|"
    r"pantalla|visual|browser|screenshot)\b",
    re.IGNORECASE,
)
DATA_RE = re.compile(
    r"\b(database|db|sql|supabase|migration|rls|schema|data|csv|etl|"
    r"postgres)\b",
    re.IGNORECASE,
)
PRODUCTION_RE = re.compile(
    r"\b(prod|production|deploy|vercel|customer|cliente|live|dns|domain)\b",
    re.IGNORECASE,
)
DEMO_PRESSURE_RE = re.compile(
    r"\b(demo|client|cliente|meeting|reuni[oó]n|deadline|due|urgent|"
    r"entrega|presentaci[oó]n|mañana|hoy)\b",
    re.IGNORECASE,
)
BLOCKER_FANOUT_RE = re.compile(
    r"\b(blocks|blocking|bloquea|desbloquea|dependency|dependencia|"
    r"unblocks|unlock)\b",
    re.IGNORECASE,
)
SLACK_CHANNEL_RE = re.compile(
    r"(?<![\w/])#(?=[a-z0-9_-]*[a-z])[a-z0-9][a-z0-9_-]{1,79}\b",
    re.IGNORECASE,
)
SLACK_ID_RE = re.compile(r"\b[CG][A-Z0-9]{8,}\b")


@dataclass(frozen=True)
class ProjectRoute:
    id: str
    name: str
    status: str
    status_type: str
    policy: str
    initiatives: tuple[str, ...]
    repo_paths: tuple[str, ...]
    github_repos: tuple[str, ...]
    vercel_projects: tuple[str, ...]
    supabase_refs: tuple[str, ...]
    slack_channel: Optional[str]
    owner: Optional[str]
    reasons: tuple[str, ...]
    missing: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class IssueDispatchPlan:
    issue_id: str
    title: str
    state: str
    state_type: str
    project: Optional[str]
    project_policy: str
    readiness_label: str
    dispatchable: bool
    runner_profile: Optional[str]
    priority_score: int
    risk_labels: tuple[str, ...]
    required_labels: tuple[str, ...]
    reasons: tuple[str, ...]
    stop_conditions: tuple[str, ...]
    updated_at: Optional[str] = None
    created_at: Optional[str] = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class DispatchDryRunReport:
    policy: dict[str, Any]
    projects: list[dict[str, Any]]
    issues: list[dict[str, Any]]
    queue: list[dict[str, Any]]
    refused: list[dict[str, Any]]

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _text(value: Any) -> str:
    return str(value or "").strip()


def _status_name(entity: Mapping[str, Any]) -> str:
    status = entity.get("status") or entity.get("state")
    if isinstance(status, Mapping):
        return _text(status.get("name"))
    return _text(status)


def _status_type(entity: Mapping[str, Any]) -> str:
    status = entity.get("status") or entity.get("state")
    if isinstance(status, Mapping):
        return _text(status.get("type"))
    return _text(entity.get("statusType"))


def _is_terminal_status(status_name: str, status_type: str) -> bool:
    return status_type.casefold() in TERMINAL_STATUS_TYPES or status_name.casefold() in TERMINAL_STATUS_NAMES


def _is_active_status(status_name: str, status_type: str) -> bool:
    return status_type.casefold() == "started" or status_name.casefold() in ACTIVE_STATUS_NAMES


def _label_names(entity: Mapping[str, Any]) -> set[str]:
    labels = entity.get("labels") or []
    if isinstance(labels, Mapping):
        labels = labels.get("nodes") or []
    names: set[str] = set()
    for label in labels:
        if isinstance(label, Mapping):
            name = _text(label.get("name"))
        else:
            name = _text(label)
        if name:
            names.add(name)
    return names


def _initiative_names(project: Mapping[str, Any]) -> tuple[str, ...]:
    out: list[str] = []
    for item in project.get("initiatives") or []:
        if isinstance(item, Mapping):
            name = _text(item.get("name"))
        else:
            name = _text(item)
        if name:
            out.append(name)
    return tuple(out)


def _owner_name(project: Mapping[str, Any]) -> Optional[str]:
    for key in ("lead", "owner"):
        value = project.get(key)
        if isinstance(value, Mapping):
            name = _text(value.get("name"))
            if name:
                return name
        elif _text(value):
            return _text(value)
    return None


def _combined_project_text(project: Mapping[str, Any]) -> str:
    return "\n".join(
        _text(project.get(key))
        for key in ("name", "summary", "description", "content", "documentContent")
        if _text(project.get(key))
    )


def _extract_repo_paths(text: str) -> tuple[str, ...]:
    paths: list[str] = []
    for match in re.finditer(r"(/Users/dagago/[^\n\]|)]+)", text):
        value = _clean_repo_path(match.group(1))
        if value and value not in paths:
            paths.append(value)
    for match in re.finditer(r"(?:Repo/carpeta local|Stack local|Proyecto):\s*`?([^`\n]+)", text, re.IGNORECASE):
        raw = match.group(1)
        for part in re.split(r"\s+\|\s+|,\s+", raw):
            part = _clean_repo_path(part)
            if part.startswith("/Users/") and part not in paths:
                paths.append(part)
    return tuple(paths)


def _clean_repo_path(value: str) -> str:
    candidate = re.split(r"[\(,;`\]\)]", value, maxsplit=1)[0]
    return candidate.strip(" `.,")


def _extract_github_repos(text: str) -> tuple[str, ...]:
    repos: list[str] = []
    for match in re.finditer(r"github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)", text):
        repo = match.group(1).rstrip(").,")
        if repo not in repos:
            repos.append(repo)
    return tuple(repos)


def _extract_vercel_projects(text: str) -> tuple[str, ...]:
    projects: list[str] = []
    for match in re.finditer(r"Vercel project:\s*([A-Za-z0-9_.-]+)", text, re.IGNORECASE):
        name = match.group(1).strip(".,")
        if name not in projects:
            projects.append(name)
    return tuple(projects)


def _extract_supabase_refs(text: str) -> tuple[str, ...]:
    refs: list[str] = []
    for match in re.finditer(r"(?:Supabase ref|supabase project ref):\s*([a-z0-9]{8,})", text, re.IGNORECASE):
        ref = match.group(1)
        if ref not in refs:
            refs.append(ref)
    if not refs and re.search(r"Supabase detectado|supabase/config\.toml", text, re.IGNORECASE):
        refs.append("present-unknown-ref")
    return tuple(refs)


def _extract_slack_channel(text: str) -> Optional[str]:
    for line in text.splitlines():
        if "slack" not in line.lower():
            continue
        channel = SLACK_CHANNEL_RE.search(line)
        if channel:
            return channel.group(0).lower()
        channel_id = SLACK_ID_RE.search(line)
        if channel_id:
            return channel_id.group(0)
    return None


def route_project(project: Mapping[str, Any]) -> ProjectRoute:
    text = _combined_project_text(project)
    name = _text(project.get("name"))
    status = _status_name(project)
    status_type = _status_type(project)
    repo_paths = _extract_repo_paths(text)
    github_repos = _extract_github_repos(text)
    vercel_projects = _extract_vercel_projects(text)
    supabase_refs = _extract_supabase_refs(text)
    initiatives = _initiative_names(project)
    missing: list[str] = []
    reasons: list[str] = []

    if _is_terminal_status(status, status_type):
        policy = PROJECT_POLICY_READ_ONLY
        reasons.append(f"project status is terminal: {status}")
    elif name in {"[ops] Daily Sweep", "Non-Digital Projects"}:
        policy = PROJECT_POLICY_NO_CODE
        reasons.append("Linear-only operating surface")
    elif PROJECT_BLOCKER_RE.search(text):
        policy = PROJECT_POLICY_BLOCKED
        reasons.append("project text contains blocked/paused signal")
    elif repo_paths:
        if _is_active_status(status, status_type):
            policy = PROJECT_POLICY_ENABLED
            reasons.append("active project with local repo evidence")
        else:
            policy = PROJECT_POLICY_READ_ONLY
            reasons.append("mapped project is not in started status")
    elif github_repos:
        if _is_active_status(status, status_type):
            policy = PROJECT_POLICY_NEEDS_MAP
            missing.append("repo_path")
            reasons.append("github repo found but local repo path is missing")
        else:
            policy = PROJECT_POLICY_READ_ONLY
            reasons.append("github-only project is not in started status")
    else:
        policy = PROJECT_POLICY_NEEDS_MAP
        missing.extend(("repo_path", "github_repo"))
        reasons.append("no repo/runtime ownership found")

    return ProjectRoute(
        id=_text(project.get("id")),
        name=name,
        status=status,
        status_type=status_type,
        policy=policy,
        initiatives=initiatives,
        repo_paths=repo_paths,
        github_repos=github_repos,
        vercel_projects=vercel_projects,
        supabase_refs=supabase_refs,
        slack_channel=_extract_slack_channel(text),
        owner=_owner_name(project),
        reasons=tuple(reasons),
        missing=tuple(missing),
    )


def build_project_routes(projects: Iterable[Mapping[str, Any]]) -> dict[str, ProjectRoute]:
    routes: dict[str, ProjectRoute] = {}
    for project in projects:
        route = route_project(project)
        if route.name:
            routes[route.name] = route
    return routes


def _project_name(issue: Mapping[str, Any]) -> Optional[str]:
    value = issue.get("project")
    if isinstance(value, Mapping):
        return _text(value.get("name")) or None
    text = _text(value)
    return text or None


def _has_ticket_quality(text: str) -> bool:
    lowered = text.lower()
    if "acceptance criteria" in lowered or "definition of done" in lowered:
        return True
    return "## purpose" in lowered and ("## deliverables" in lowered or "## acceptance criteria" in lowered)


def _risk_labels(text: str) -> tuple[str, ...]:
    labels: list[str] = []
    if PRODUCTION_RE.search(text):
        labels.append("risk:production")
    if FRONTEND_RE.search(text):
        labels.append("risk:client-facing")
    if DATA_RE.search(text):
        labels.append("risk:data-migration")
    if HUMAN_BLOCKER_RE.search(text):
        labels.append("risk:credentialed-action")
    return tuple(dict.fromkeys(labels))


def _select_runner(text: str, readiness_label: str) -> Optional[str]:
    if readiness_label == READINESS_REVIEW_ONLY:
        return "stxp-reviewer"
    if readiness_label == READINESS_RESEARCH:
        return "stxp-research-scout"
    if readiness_label != READINESS_AUTO:
        return None
    if FRONTEND_RE.search(text):
        return "stxp-product-builder"
    if DATA_RE.search(text) or PRODUCTION_RE.search(text):
        return "stxp-codex-builder"
    return "stxp-codex-builder"


def _parse_date(value: Any) -> Optional[date]:
    if not value:
        return None
    text = str(value).strip()
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _parse_datetime(value: Any) -> Optional[datetime]:
    if not value:
        return None
    text = str(value).strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _age_hours(value: Any, *, now: Optional[datetime] = None) -> Optional[float]:
    parsed = _parse_datetime(value)
    if not parsed:
        return None
    now = now or datetime.now(timezone.utc)
    return (now - parsed).total_seconds() / 3600


def _priority_score(
    issue: Mapping[str, Any],
    state: str,
    readiness_label: str,
    risks: tuple[str, ...],
    *,
    body: str,
    project_policy: str,
) -> int:
    priority = issue.get("priority")
    value = 0
    if isinstance(priority, Mapping):
        value = int(priority.get("value") or 0)
    else:
        try:
            value = int(priority or 0)
        except (TypeError, ValueError):
            value = 0
    score = {1: 400, 2: 300, 3: 200, 4: 100}.get(value, 0)
    if readiness_label == READINESS_REVIEW_ONLY:
        score += 250
    if state == "In Progress":
        score += 50
    if "risk:production" in risks:
        score += 30
    due = _parse_date(issue.get("dueDate") or issue.get("due_date"))
    if due:
        days_until_due = (due - date.today()).days
        if days_until_due < 0:
            score += 180
        elif days_until_due <= 1:
            score += 160
        elif days_until_due <= 7:
            score += 90
    if DEMO_PRESSURE_RE.search(body):
        score += 80
    if BLOCKER_FANOUT_RE.search(body):
        score += 70
    if readiness_label == READINESS_REVIEW_ONLY:
        stale_hours = _age_hours(issue.get("updatedAt") or issue.get("updated_at"))
        if stale_hours and stale_hours >= 48:
            score += 120
    created_hours = _age_hours(issue.get("createdAt") or issue.get("created_at"))
    labels = _label_names(issue)
    if "transcript-derived" in labels and created_hours is not None and created_hours <= 48:
        score += 45
    if project_policy == PROJECT_POLICY_ENABLED:
        score += 20
    elif project_policy == PROJECT_POLICY_NO_CODE:
        score += 5
    return score


def classify_issue(issue: Mapping[str, Any], project_routes: Mapping[str, ProjectRoute]) -> IssueDispatchPlan:
    issue_id = _text(issue.get("identifier") or issue.get("id"))
    title = _text(issue.get("title"))
    body = "\n".join(_text(issue.get(key)) for key in ("title", "description", "text") if _text(issue.get(key)))
    labels = _label_names(issue)
    state = _status_name(issue)
    state_type = _status_type(issue)
    project_name = _project_name(issue)
    route = project_routes.get(project_name or "")
    project_policy = route.policy if route else PROJECT_POLICY_NEEDS_MAP
    reasons: list[str] = []
    stop_conditions: list[str] = []
    required_labels: list[str] = []

    if _is_terminal_status(state, state_type):
        readiness = READINESS_HUMAN
        reasons.append(f"terminal issue state: {state}")
    elif state.casefold() in BLOCKED_STATUS_NAMES:
        readiness = READINESS_HUMAN
        reasons.append("blocked workflow state")
        stop_conditions.append("blocked workflow state must be resolved by owner")
    elif labels & KILL_SWITCH_LABELS:
        readiness = READINESS_HUMAN
        reasons.append("kill-switch label present")
        stop_conditions.append("automation paused by label")
    elif labels & BLOCKER_LABELS:
        readiness = READINESS_HUMAN
        reasons.append("blocker label present")
        stop_conditions.append("blocked label must be resolved by owner")
    elif READINESS_DISPATCH_FAILED in labels:
        readiness = READINESS_DISPATCH_FAILED
        reasons.append("dispatch failed label present")
        stop_conditions.append("failed dispatch must be triaged before requeue")
    elif labels & DISPATCH_IN_FLIGHT_LABELS:
        readiness = READINESS_HUMAN
        reasons.append("dispatch lifecycle label present")
        stop_conditions.append("existing dispatch lifecycle must finish before requeue")
    elif state.casefold() in IN_REVIEW_STATUS_NAMES:
        readiness = READINESS_REVIEW_ONLY
        reasons.append("issue is waiting at the review gate")
    elif state.casefold() in IN_PROGRESS_STATUS_NAMES:
        readiness = READINESS_HUMAN
        reasons.append("issue already in progress")
        stop_conditions.append("active in-progress work must be reviewed before requeue")
    elif project_policy == PROJECT_POLICY_NEEDS_MAP:
        readiness = READINESS_PROJECT_MAP
        reasons.append("project route is missing repo/runtime ownership")
        stop_conditions.append("project map required before dispatch")
    elif project_policy in {PROJECT_POLICY_BLOCKED, PROJECT_POLICY_READ_ONLY, PROJECT_POLICY_NO_CODE}:
        readiness = READINESS_HUMAN
        reasons.append(f"project policy is {project_policy}")
        stop_conditions.append("project policy must be changed before dispatch")
    elif HUMAN_BLOCKER_RE.search(body):
        readiness = READINESS_HUMAN
        reasons.append("human/client/credential blocker signal in text")
        stop_conditions.append("human input required")
    elif RESEARCH_RE.search(body):
        readiness = READINESS_RESEARCH
        reasons.append("research-first signal in issue text")
    elif not _has_ticket_quality(body):
        readiness = READINESS_SCRUM
        reasons.append("issue lacks explicit AC/DoD or Purpose+Deliverables")
    else:
        readiness = READINESS_AUTO
        reasons.append("issue passes dry-run readiness checks")

    required_labels.append(readiness)
    risks = _risk_labels(body)
    required_labels.extend(risks)
    runner = _select_runner(body, readiness)
    dispatchable = readiness in {READINESS_AUTO, READINESS_RESEARCH, READINESS_REVIEW_ONLY}
    if not runner:
        dispatchable = False

    if dispatchable and not stxp.SAFE_PHASE0_POLICY.allows_dispatch(
        project=project_name or "",
        runner=runner,
        dry_run=True,
    )[0]:
        dispatchable = False
        reasons.append("safe phase-0 policy refused even dry-run dispatch")

    return IssueDispatchPlan(
        issue_id=issue_id,
        title=title,
        state=state,
        state_type=state_type,
        project=project_name,
        project_policy=project_policy,
        readiness_label=readiness,
        dispatchable=dispatchable,
        runner_profile=runner,
        priority_score=_priority_score(
            issue,
            state,
            readiness,
            risks,
            body=body,
            project_policy=project_policy,
        ),
        risk_labels=risks,
        required_labels=tuple(dict.fromkeys(required_labels)),
        reasons=tuple(reasons),
        stop_conditions=tuple(stop_conditions),
        updated_at=_text(issue.get("updatedAt") or issue.get("updated_at")) or None,
        created_at=_text(issue.get("createdAt") or issue.get("created_at")) or None,
    )


def dry_run_dispatch(
    *,
    projects: Iterable[Mapping[str, Any]],
    issues: Iterable[Mapping[str, Any]],
) -> DispatchDryRunReport:
    routes = build_project_routes(projects)
    plans = [classify_issue(issue, routes) for issue in issues]
    queue = sorted(
        (plan for plan in plans if plan.dispatchable),
        key=lambda plan: (-plan.priority_score, plan.issue_id),
    )
    refused = [plan for plan in plans if not plan.dispatchable]
    return DispatchDryRunReport(
        policy=asdict(stxp.SAFE_PHASE0_POLICY),
        projects=[route.as_dict() for route in sorted(routes.values(), key=lambda r: r.name)],
        issues=[plan.as_dict() for plan in plans],
        queue=[plan.as_dict() for plan in queue],
        refused=[plan.as_dict() for plan in refused],
    )


def normalize_linear_connection_payload(payload: Any, key: str) -> list[Mapping[str, Any]]:
    """Accept raw Linear MCP output shapes or a direct list of entities."""

    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, Mapping)]
    if isinstance(payload, Mapping):
        value = payload.get(key)
        if value is None:
            value = payload.get("nodes")
        if isinstance(value, Mapping):
            value = value.get("nodes")
        if isinstance(value, list):
            return [item for item in value if isinstance(item, Mapping)]
    return []
