"""Runner adapter and sandbox planning for STXP worker lanes."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
import re
import shlex
from typing import Any, Iterable, Optional


IMPLEMENTER_PROFILES = {"stxp-codex-builder", "stxp-product-builder"}
REVIEW_PROFILES = {"stxp-reviewer", "stxp-browser-qa"}
NO_REPO_PROFILES = {"stxp-linear-ops", "stxp-scrum-master", "stxp-research-scout", "stxp-slack-reporter"}
VALID_RUNNER_PROFILES = IMPLEMENTER_PROFILES | REVIEW_PROFILES | NO_REPO_PROFILES


@dataclass(frozen=True)
class RunnerPlan:
    issue_id: str
    runner_profile: str
    allowed: bool
    branch: Optional[str]
    worktree_path: Optional[str]
    command: Optional[str]
    required_labels: tuple[str, ...]
    stop_conditions: tuple[str, ...]
    reasons: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _slug(value: str) -> str:
    lowered = value.lower()
    lowered = re.sub(r"[^a-z0-9]+", "-", lowered)
    return lowered.strip("-")[:48] or "work"


def build_runner_plan(
    *,
    issue_id: str,
    title: str,
    runner_profile: str,
    project_policy: str,
    repo_paths: Iterable[str] = (),
    risk_labels: Iterable[str] = (),
    dirty_worktree: bool = False,
) -> RunnerPlan:
    repo_paths = tuple(path for path in repo_paths if path)
    risk_labels = tuple(risk_labels)
    reasons: list[str] = []
    stops: list[str] = []
    allowed = True
    repo_dirs = [Path(path).expanduser() for path in repo_paths]

    if runner_profile not in VALID_RUNNER_PROFILES:
        allowed = False
        stops.append(f"unknown runner profile: {runner_profile}")
    if project_policy in {"blocked", "read-only", "needs-project-map", "no-code"} and runner_profile in IMPLEMENTER_PROFILES:
        allowed = False
        stops.append(f"project policy is {project_policy}")
    if runner_profile in IMPLEMENTER_PROFILES and not repo_paths:
        allowed = False
        stops.append("repo/runtime map required before implementation")
    if runner_profile in IMPLEMENTER_PROFILES and repo_paths:
        invalid_repo_paths = [
            str(path)
            for path in repo_dirs
            if not path.is_absolute() or not path.is_dir()
        ]
        if invalid_repo_paths:
            allowed = False
            stops.append("repo path must be an existing absolute directory: " + ", ".join(invalid_repo_paths))
    if dirty_worktree:
        allowed = False
        stops.append("dirty worktree must be isolated or reconciled before runner starts")
    if "risk:credentialed-action" in risk_labels and runner_profile in IMPLEMENTER_PROFILES:
        allowed = False
        stops.append("credentialed action requires human-controlled runner path")

    slug = _slug(f"{issue_id}-{title}")
    branch = None
    primary_repo = repo_dirs[0] if repo_dirs and repo_dirs[0].is_absolute() and repo_dirs[0].is_dir() else None
    worktree_path = (
        str(primary_repo / ".worktrees" / "hermes-<generated>")
        if primary_repo and runner_profile in IMPLEMENTER_PROFILES
        else None
    )
    if allowed:
        reasons.append("runner adapter passed sandbox/git discipline checks")
    else:
        reasons.append("runner adapter refused unsafe dispatch")

    command = None
    if allowed:
        parts = ["hermes", "--profile", runner_profile, "chat"]
        if runner_profile in IMPLEMENTER_PROFILES:
            parts.extend(["--worktree", "-q", f"{issue_id}: {title}"])
        else:
            parts.extend(["-q", f"{issue_id}: {title}"])
        command_body = " ".join(shlex.quote(part) for part in parts)
        if runner_profile in IMPLEMENTER_PROFILES and primary_repo:
            command = f"cd {shlex.quote(str(primary_repo))} && {command_body}"
        else:
            command = command_body

    labels = ["dispatch:queued"]
    if not allowed:
        labels = ["dispatch:paused"]
    return RunnerPlan(
        issue_id=issue_id,
        runner_profile=runner_profile,
        allowed=allowed,
        branch=branch,
        worktree_path=worktree_path,
        command=command,
        required_labels=tuple(labels),
        stop_conditions=tuple(dict.fromkeys(stops)),
        reasons=tuple(reasons),
    )
