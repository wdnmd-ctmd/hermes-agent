from __future__ import annotations

import json
import os
import re
import stat
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, model_validator

from .primary_state_store import load_primary_state
from .store import default_patch_log_path

_SAFE_SLUG_RE = re.compile(r"[^a-z0-9-]+")


class AskLocalRuntimePaths(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    tenant_id: str
    run_id: str
    runtime_dir: str
    journal_path: str
    health_path: str
    rollback_snapshot_path: str
    heartbeat_path: str
    controller_log_path: str
    explicit_path_required: bool = True
    local_runtime_only: bool = True
    no_default_patch_log_write: bool = True
    no_runtime_switch: bool = True
    no_live_execution: bool = True
    no_service_restart: bool = True

    @model_validator(mode="after")
    def _validate_flags_and_paths(self) -> "AskLocalRuntimePaths":
        if not all(
            (
                self.explicit_path_required,
                self.local_runtime_only,
                self.no_default_patch_log_write,
                self.no_runtime_switch,
                self.no_live_execution,
                self.no_service_restart,
            )
        ):
            raise ValueError("ASK local runtime safety flags must be true")
        if _same_path(Path(self.journal_path), default_patch_log_path()):
            raise ValueError("ASK local runtime journal path must not equal default patch log path")
        return self


class AskLocalRuntimeStatus(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    status: str
    mode: str
    checked_at: str
    pid: int | None = None
    journal_path: str
    journal_exists: bool
    journal_count: int | None = None
    journal_hash: str | None = None
    state_hash: str | None = None
    heartbeat_path: str | None = None
    heartbeat_status: str | None = None
    heartbeat_pid: int | None = None
    error_type: str | None = None
    error: str | None = None
    explicit_journal_path_required: bool = True
    local_observer_only: bool = True
    no_global_runtime_switch: bool = True
    no_gateway_wiring: bool = True
    no_run_agent_wiring: bool = True
    no_model_tools_wiring: bool = True
    no_service_restart: bool = True
    no_live_tool_dispatch: bool = True

    @model_validator(mode="after")
    def _validate_safety_flags(self) -> "AskLocalRuntimeStatus":
        if not all(
            (
                self.explicit_journal_path_required,
                self.local_observer_only,
                self.no_global_runtime_switch,
                self.no_gateway_wiring,
                self.no_run_agent_wiring,
                self.no_model_tools_wiring,
                self.no_service_restart,
                self.no_live_tool_dispatch,
            )
        ):
            raise ValueError("ASK local runtime status safety flags must be true")
        return self


def build_ask_local_runtime_paths(
    tenant_id: str,
    *,
    run_id: str | None = None,
    base_dir: str | Path | None = None,
    create: bool = False,
) -> AskLocalRuntimePaths:
    tenant_slug = _safe_runtime_slug(tenant_id, label="tenant_id")
    run_slug = _safe_runtime_slug(_new_run_id() if run_id is None else run_id, label="run_id")
    if base_dir is None:
        raise ValueError("base_dir must be explicit for ASK local runtime paths")
    root = Path(base_dir).expanduser()
    if not root.is_absolute():
        raise ValueError("base_dir must be an absolute explicit path for ASK local runtime paths")
    _reject_symlink_components(root, label="base_dir")
    if root.exists() and not root.is_dir():
        raise ValueError("base_dir must be a directory")

    runtime_dir = root / tenant_slug / run_slug
    paths = AskLocalRuntimePaths(
        tenant_id=tenant_slug,
        run_id=run_slug,
        runtime_dir=str(runtime_dir),
        journal_path=str(runtime_dir / "journal.jsonl"),
        health_path=str(runtime_dir / "health.json"),
        rollback_snapshot_path=str(runtime_dir / "rollback_snapshot.json"),
        heartbeat_path=str(runtime_dir / "heartbeat.json"),
        controller_log_path=str(runtime_dir / "controller.log"),
    )
    if create:
        runtime_path = Path(paths.runtime_dir)
        _reject_symlink_components(runtime_path, label="runtime_dir")
        runtime_path.mkdir(parents=True, exist_ok=True)
        _reject_symlink_components(runtime_path, label="runtime_dir")
    return paths


def ask_local_runtime_status(
    journal_path: str | Path,
    *,
    heartbeat_path: str | Path | None = None,
    mode: str = "status_once",
    pid: int | None = None,
    checked_at: str | None = None,
) -> AskLocalRuntimeStatus:
    journal = Path(journal_path).expanduser()
    heartbeat = str(Path(heartbeat_path).expanduser()) if heartbeat_path is not None else None
    heartbeat_summary = _read_heartbeat_summary(heartbeat_path)
    timestamp = checked_at or datetime.now(timezone.utc).isoformat()
    process_id = pid if pid is not None else os.getpid()

    try:
        snapshot = load_primary_state(journal)
    except Exception as exc:
        return AskLocalRuntimeStatus(
            status="blocked",
            mode=mode,
            checked_at=timestamp,
            pid=process_id,
            journal_path=str(journal),
            journal_exists=journal.exists(),
            heartbeat_path=heartbeat,
            heartbeat_status=heartbeat_summary.get("status"),
            heartbeat_pid=heartbeat_summary.get("pid"),
            error_type=type(exc).__name__,
            error=str(exc)[:300],
        )

    return AskLocalRuntimeStatus(
        status="ready",
        mode=mode,
        checked_at=timestamp,
        pid=process_id,
        journal_path=str(journal),
        journal_exists=journal.exists(),
        journal_count=snapshot.envelope_count,
        journal_hash=snapshot.journal_hash,
        state_hash=snapshot.state_hash,
        heartbeat_path=heartbeat,
        heartbeat_status=heartbeat_summary.get("status"),
        heartbeat_pid=heartbeat_summary.get("pid"),
    )


def ask_local_runtime_json_schema() -> dict[str, Any]:
    return {
        "title": "AskLocalRuntime",
        "type": "object",
        "description": "Explicit-path local ASK runtime path bundle and read-only observer status.",
        "properties": {
            "paths": AskLocalRuntimePaths.model_json_schema(mode="serialization"),
            "status": AskLocalRuntimeStatus.model_json_schema(mode="serialization"),
            "safety": {
                "type": "object",
                "properties": {
                    "explicit_path_required": {"const": True},
                    "local_runtime_only": {"const": True},
                    "no_default_patch_log_write": {"const": True},
                    "no_runtime_switch": {"const": True},
                    "no_live_execution": {"const": True},
                    "no_service_restart": {"const": True},
                },
            },
        },
    }


def _safe_runtime_slug(value: str, *, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be non-empty")
    raw = value.strip()
    if raw in {".", ".."} or ".." in raw or "/" in raw or "\\" in raw:
        raise ValueError(f"{label} must not contain path traversal or separators")
    lowered = raw.lower()
    slug = _SAFE_SLUG_RE.sub("-", lowered).strip("-")
    slug = re.sub(r"-+", "-", slug)
    if not slug or slug in {".", ".."}:
        raise ValueError(f"{label} must contain at least one safe slug character")
    return slug


def _new_run_id() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _same_path(left: Path, right: Path) -> bool:
    return left.expanduser().resolve(strict=False) == right.expanduser().resolve(strict=False)


def _reject_symlink_components(path: Path, *, label: str) -> None:
    expanded = path.expanduser()
    if expanded.is_symlink():
        raise ValueError(f"{label} must not be a symlink")
    for candidate in (expanded.parent, *expanded.parent.parents):
        if candidate.is_symlink():
            raise ValueError(f"{label} parent component must not be a symlink")
        if candidate.exists() and not candidate.is_dir():
            raise ValueError(f"{label} parent path must be a directory")


def _read_heartbeat_summary(path: str | Path | None) -> dict[str, Any]:
    if path is None:
        return {}
    heartbeat = Path(path).expanduser()
    if not heartbeat.exists() or not heartbeat.is_file():
        return {}
    try:
        _reject_symlink_components(heartbeat, label="heartbeat_path")
        payload = _read_json_no_follow(heartbeat)
    except (OSError, ValueError, json.JSONDecodeError):
        return {}
    if not isinstance(payload, dict):
        return {}
    summary: dict[str, Any] = {}
    status = payload.get("status")
    pid = payload.get("pid")
    if isinstance(status, str):
        summary["status"] = status[:80]
    if isinstance(pid, int):
        summary["pid"] = pid
    return summary


def _read_json_no_follow(path: Path) -> Any:
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("heartbeat_path must be a regular file")
        with os.fdopen(fd, "r", encoding="utf-8") as handle:
            fd = -1
            return json.load(handle)
    finally:
        if fd >= 0:
            os.close(fd)


__all__ = [
    "AskLocalRuntimePaths",
    "AskLocalRuntimeStatus",
    "build_ask_local_runtime_paths",
    "ask_local_runtime_status",
    "ask_local_runtime_json_schema",
]
