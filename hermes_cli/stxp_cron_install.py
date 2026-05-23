"""Safe Hermes cron installation planning for the STXP execution OS."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import re
import shlex
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

from hermes_constants import get_default_hermes_root
from hermes_cli.stxp_activation import (
    ActivationConfig,
    CronJobSpec,
    plan_activation,
)


DEFAULT_HERMES_HOME = Path("~/.hermes").expanduser()
DEFAULT_SCRIPTS_DIR = DEFAULT_HERMES_HOME / "scripts"
MANAGED_SUBDIR = "stxp"
MANAGED_MARKER = "managed-by: stxp-global-agent-execution-os"


@dataclass(frozen=True)
class CronInstallJobPlan:
    name: str
    schedule: str
    command: str
    reason: str
    profile: str
    no_agent: bool
    desired_enabled: bool
    existing_job_id: Optional[str]
    existing_enabled: Optional[bool]
    action: str
    script_relative_path: str
    script_path: str
    profile_dir: str
    script_sha256: str
    create_command: str

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class CronInstallPlan:
    activation_phase: str
    activation_allowed: bool
    apply_cron_allowed: bool
    blockers: tuple[str, ...]
    warnings: tuple[str, ...]
    jobs: tuple[dict[str, Any], ...]
    counts: dict[str, int]
    scripts_dir: str
    activation: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class CronInstallApplyResult:
    applied_scripts: bool
    applied_cron: bool
    refused: tuple[str, ...]
    scripts_written: tuple[str, ...]
    jobs_created: tuple[str, ...]
    jobs_updated: tuple[str, ...]
    jobs_paused: tuple[str, ...]
    jobs_resumed: tuple[str, ...]
    plan: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def slugify_job_name(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return slug or "stxp-job"


def script_relative_path(spec: CronJobSpec) -> str:
    return f"{MANAGED_SUBDIR}/{slugify_job_name(spec.name)}.sh"


def scripts_dir_for_profile(base_scripts_dir: Path, profile: str) -> Path:
    base = base_scripts_dir.expanduser()
    if profile in {"", "default"}:
        return base
    root = base.parent if base.name == "scripts" else base
    return root / "profiles" / profile / "scripts"


def default_scripts_dir() -> Path:
    return get_default_hermes_root() / "scripts"


def render_script(spec: CronJobSpec) -> str:
    return "\n".join(
        [
            "#!/usr/bin/env bash",
            "set -euo pipefail",
            f"# {MANAGED_MARKER}",
            f"# job: {spec.name}",
            f"# reason: {spec.reason}",
            "",
            spec.command,
            "",
        ]
    )


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _schedule_display(job: Mapping[str, Any]) -> str:
    display = str(job.get("schedule_display") or "").strip()
    if display:
        return display
    schedule = job.get("schedule")
    if isinstance(schedule, Mapping):
        for key in ("display", "expr", "value"):
            value = str(schedule.get(key) or "").strip()
            if value:
                return value
    return str(schedule or "").strip()


def _managed_job_by_name(current_jobs: Iterable[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    out: dict[str, Mapping[str, Any]] = {}
    for job in current_jobs:
        name = str(job.get("name") or "").strip()
        if name.startswith("stxp-"):
            out.setdefault(name, job)
    return out


def _create_command(job: CronInstallJobPlan) -> str:
    parts = [
        "hermes",
        "cron",
        "create",
        job.schedule,
        "--name",
        job.name,
        "--script",
        job.script_relative_path,
        "--profile",
        job.profile,
        "--no-agent",
    ]
    return " ".join(shlex.quote(str(part)) for part in parts)


def _job_action(spec: CronJobSpec, existing: Optional[Mapping[str, Any]], script_rel: str) -> str:
    if existing is None:
        return "create" if spec.enabled else "write-script-only"

    existing_enabled = bool(existing.get("enabled", True))
    needs_update = (
        _schedule_display(existing) != spec.schedule
        or str(existing.get("script") or "") != script_rel
        or bool(existing.get("no_agent")) != spec.no_agent
        or str(existing.get("profile") or "") != spec.profile
    )
    if spec.enabled:
        if not existing_enabled:
            return "update-and-resume" if needs_update else "resume"
        return "update" if needs_update else "noop"
    if existing_enabled:
        return "pause"
    return "update-disabled" if needs_update else "noop-disabled"


def build_cron_install_plan(
    config: ActivationConfig,
    *,
    report: Optional[Mapping[str, Any]] = None,
    current_jobs: Iterable[Mapping[str, Any]] = (),
    scripts_dir: Optional[Path] = None,
) -> CronInstallPlan:
    activation = plan_activation(config, report=report)
    jobs_by_name = _managed_job_by_name(current_jobs)
    script_root = (scripts_dir or default_scripts_dir()).expanduser()
    job_plans: list[CronInstallJobPlan] = []

    for raw in activation.cron_jobs:
        spec = CronJobSpec(**raw)
        rel = script_relative_path(spec)
        body = render_script(spec)
        existing = jobs_by_name.get(spec.name)
        existing_id = str(existing.get("id")) if existing and existing.get("id") else None
        existing_enabled = bool(existing.get("enabled", True)) if existing else None
        profile_script_root = scripts_dir_for_profile(script_root, spec.profile)
        profile_dir = profile_script_root.parent if spec.profile not in {"", "default"} else script_root.parent
        script_path = profile_script_root / rel
        placeholder = CronInstallJobPlan(
            name=spec.name,
            schedule=spec.schedule,
            command=spec.command,
            reason=spec.reason,
            profile=spec.profile,
            no_agent=spec.no_agent,
            desired_enabled=spec.enabled,
            existing_job_id=existing_id,
            existing_enabled=existing_enabled,
            action=_job_action(spec, existing, rel),
            script_relative_path=rel,
            script_path=str(script_path),
            profile_dir=str(profile_dir),
            script_sha256=_sha(body),
            create_command="",
        )
        job_plans.append(
            CronInstallJobPlan(
                **{
                    **placeholder.as_dict(),
                    "create_command": _create_command(placeholder),
                }
            )
        )

    counts: dict[str, int] = {}
    for job in job_plans:
        counts[job.action] = counts.get(job.action, 0) + 1

    return CronInstallPlan(
        activation_phase=activation.phase,
        activation_allowed=activation.allowed,
        apply_cron_allowed=activation.allowed,
        blockers=activation.blockers,
        warnings=activation.warnings,
        jobs=tuple(job.as_dict() for job in job_plans),
        counts=counts,
        scripts_dir=str(script_root),
        activation=activation.as_dict(),
    )


PROFILE_SENTINELS = ("SOUL.md", ".env", "config.yaml", "profile.yaml", "skills")


def _profile_initialized(profile_dir: Path) -> bool:
    return profile_dir.is_dir() and any((profile_dir / name).exists() for name in PROFILE_SENTINELS)


def _profile_preflight_errors(jobs: Iterable[Mapping[str, Any]]) -> tuple[str, ...]:
    required: dict[str, Path] = {}
    for job in jobs:
        profile = str(job.get("profile") or "").strip()
        if profile in {"", "default"}:
            continue
        required.setdefault(profile, Path(str(job["profile_dir"])).expanduser())

    errors: list[str] = []
    for profile, profile_dir in sorted(required.items()):
        if not _profile_initialized(profile_dir):
            errors.append(f"{profile} ({profile_dir})")
    return tuple(errors)


def _cron_script_resolution_errors(jobs: Iterable[Mapping[str, Any]]) -> tuple[str, ...]:
    errors: list[str] = []
    root_scripts_dir = default_scripts_dir()
    cron_actions = {"create", "update", "update-and-resume", "resume"}
    for job in jobs:
        if str(job.get("action") or "") not in cron_actions:
            continue
        profile = str(job.get("profile") or "").strip()
        expected = scripts_dir_for_profile(root_scripts_dir, profile).resolve()
        script_path = Path(str(job.get("script_path") or "")).expanduser().resolve()
        try:
            script_path.relative_to(expected)
        except ValueError:
            errors.append(f"{job.get('name')} outside {expected}: {script_path}")
    return tuple(errors)


def _write_script(job: Mapping[str, Any]) -> str:
    path = Path(str(job["script_path"])).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    spec = CronJobSpec(
        name=str(job["name"]),
        schedule=str(job["schedule"]),
        command=str(job["command"]),
        enabled=bool(job["desired_enabled"]),
        no_agent=bool(job["no_agent"]),
        profile=str(job["profile"]),
        reason=str(job["reason"]),
    )
    path.write_text(render_script(spec), encoding="utf-8")
    path.chmod(0o700)
    return str(path)


def _script_content_errors(jobs: Iterable[Mapping[str, Any]]) -> tuple[str, ...]:
    errors: list[str] = []
    for job in jobs:
        if not bool(job.get("desired_enabled")):
            continue
        path = Path(str(job.get("script_path") or "")).expanduser()
        expected_sha = str(job.get("script_sha256") or "")
        if not path.exists():
            errors.append(f"missing {path}")
            continue
        try:
            actual_sha = _sha(path.read_text(encoding="utf-8"))
        except OSError as exc:
            errors.append(f"unreadable {path}: {exc}")
            continue
        if expected_sha and actual_sha != expected_sha:
            errors.append(f"stale {path}: sha256 {actual_sha} != planned {expected_sha}")
    return tuple(errors)


def apply_cron_install_plan(
    plan: CronInstallPlan,
    *,
    apply_scripts: bool,
    apply_cron: bool,
) -> CronInstallApplyResult:
    scripts_written: list[str] = []
    jobs_created: list[str] = []
    jobs_updated: list[str] = []
    jobs_paused: list[str] = []
    jobs_resumed: list[str] = []
    refused: list[str] = []
    profile_errors = _profile_preflight_errors(plan.jobs)
    scripts_applied = apply_scripts and not profile_errors

    if apply_scripts and profile_errors:
        refused.append(
            "script write refused: required Hermes profiles missing or not initialized: "
            + ", ".join(profile_errors)
        )
    elif apply_scripts:
        for job in plan.jobs:
            scripts_written.append(_write_script(job))

    if apply_cron and not plan.apply_cron_allowed:
        refused.append(
            "cron create/resume refused: activation gate is not allowed; existing managed jobs may still be paused"
        )
    if apply_cron and plan.apply_cron_allowed and profile_errors:
        refused.append(
            "cron apply refused: required Hermes profiles missing or not initialized: "
            + ", ".join(profile_errors)
        )
        return CronInstallApplyResult(
            applied_scripts=scripts_applied,
            applied_cron=False,
            refused=tuple(refused),
            scripts_written=tuple(scripts_written),
            jobs_created=tuple(jobs_created),
            jobs_updated=tuple(jobs_updated),
            jobs_paused=tuple(jobs_paused),
            jobs_resumed=tuple(jobs_resumed),
            plan=plan.as_dict(),
        )
    script_resolution_errors = _cron_script_resolution_errors(plan.jobs) if apply_cron and plan.apply_cron_allowed else ()
    if script_resolution_errors:
        refused.append(
            "cron apply refused: wrapper scripts are outside active profile script roots: "
            + "; ".join(script_resolution_errors)
        )
        return CronInstallApplyResult(
            applied_scripts=scripts_applied,
            applied_cron=False,
            refused=tuple(refused),
            scripts_written=tuple(scripts_written),
            jobs_created=tuple(jobs_created),
            jobs_updated=tuple(jobs_updated),
            jobs_paused=tuple(jobs_paused),
            jobs_resumed=tuple(jobs_resumed),
            plan=plan.as_dict(),
        )
    if apply_cron:
        script_content_errors = _script_content_errors(plan.jobs) if plan.apply_cron_allowed else ()
        if script_content_errors:
            refused.append("cron apply refused: wrapper script content mismatch: " + "; ".join(script_content_errors))
            return CronInstallApplyResult(
                applied_scripts=scripts_applied,
                applied_cron=False,
                refused=tuple(refused),
                scripts_written=tuple(scripts_written),
                jobs_created=tuple(jobs_created),
                jobs_updated=tuple(jobs_updated),
                jobs_paused=tuple(jobs_paused),
                jobs_resumed=tuple(jobs_resumed),
                plan=plan.as_dict(),
            )
        from cron.jobs import create_job, pause_job, resume_job, update_job

        for job in plan.jobs:
            action = str(job["action"])
            desired_enabled = bool(job["desired_enabled"])
            existing_id = job.get("existing_job_id")
            if not plan.apply_cron_allowed and action not in {"pause", "update-disabled", "noop", "noop-disabled"}:
                continue
            updates = {
                "prompt": "",
                "schedule": str(job["schedule"]),
                "script": str(job["script_relative_path"]),
                "profile": str(job["profile"]),
                "no_agent": bool(job["no_agent"]),
            }
            if action == "create" and desired_enabled:
                created = create_job(
                    prompt="",
                    schedule=str(job["schedule"]),
                    name=str(job["name"]),
                    deliver="local",
                    script=str(job["script_relative_path"]),
                    profile=str(job["profile"]),
                    no_agent=bool(job["no_agent"]),
                )
                jobs_created.append(str(created["id"]))
                continue
            if not existing_id:
                continue
            if action in {"update", "update-disabled", "update-and-resume"}:
                update_job(str(existing_id), updates)
                jobs_updated.append(str(existing_id))
            if action in {"resume", "update-and-resume"}:
                resume_job(str(existing_id))
                jobs_resumed.append(str(existing_id))
            if action == "pause":
                pause_job(str(existing_id), reason="STXP activation gate disabled")
                jobs_paused.append(str(existing_id))

    return CronInstallApplyResult(
        applied_scripts=scripts_applied,
        applied_cron=apply_cron and not refused,
        refused=tuple(refused),
        scripts_written=tuple(scripts_written),
        jobs_created=tuple(jobs_created),
        jobs_updated=tuple(jobs_updated),
        jobs_paused=tuple(jobs_paused),
        jobs_resumed=tuple(jobs_resumed),
        plan=plan.as_dict(),
    )
