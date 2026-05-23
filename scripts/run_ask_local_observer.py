#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import signal
import stat
import sys
import time
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from patch_loop import ask_local_runtime_status, build_ask_local_runtime_paths  # noqa: E402

_STOP_REQUESTED = False


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if args.base_dir is None:
        print(json.dumps({"status": "blocked", "reason": "base_dir must be explicit"}, sort_keys=True), file=sys.stderr)
        return 2
    _install_signal_handlers()

    try:
        paths = build_ask_local_runtime_paths(
            args.tenant,
            run_id=args.run_id,
            base_dir=args.base_dir,
            create=True,
        )
        _validate_output_paths(paths)
    except ValueError as exc:
        print(json.dumps({"status": "blocked", "reason": str(exc)}, sort_keys=True), file=sys.stderr)
        return 2

    if args.mode == "status-once":
        status = ask_local_runtime_status(
            paths.journal_path,
            heartbeat_path=paths.heartbeat_path,
            mode="status_once",
        )
        payload = status.model_dump(mode="json")
        try:
            _write_json(paths.health_path, payload)
            _write_json(paths.heartbeat_path, payload)
        except ValueError as exc:
            return _blocked(str(exc))
        print(_summary_json(paths, status=payload, iterations=1))
        return 0 if status.status == "ready" else 1

    iterations = 0
    while not _STOP_REQUESTED:
        status = ask_local_runtime_status(
            paths.journal_path,
            heartbeat_path=paths.heartbeat_path,
            mode="read_only_observer",
        )
        payload = status.model_dump(mode="json")
        try:
            _write_json(paths.health_path, payload)
            _write_json(paths.heartbeat_path, payload)
        except ValueError as exc:
            return _blocked(str(exc))
        iterations += 1
        if args.max_iterations is not None and iterations >= args.max_iterations:
            break
        time.sleep(max(args.interval, 0.0))

    final_status = ask_local_runtime_status(
        paths.journal_path,
        heartbeat_path=paths.heartbeat_path,
        mode="read_only_observer",
    )
    final_payload = final_status.model_dump(mode="json")
    final_payload["status"] = "stopped" if final_status.status == "ready" else final_status.status
    try:
        _write_json(paths.health_path, final_payload)
        _write_json(paths.heartbeat_path, final_payload)
    except ValueError as exc:
        return _blocked(str(exc))
    print(_summary_json(paths, status=final_payload, iterations=iterations))
    return 0 if final_status.status == "ready" else 1


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run a local read-only ASK observer over an explicit runtime journal.")
    parser.add_argument("--mode", required=True, choices=["status-once", "heartbeat"])
    parser.add_argument("--tenant", required=True)
    parser.add_argument("--run-id")
    parser.add_argument("--base-dir")
    parser.add_argument("--interval", type=float, default=30.0)
    parser.add_argument("--max-iterations", type=int)
    return parser


def _install_signal_handlers() -> None:
    signal.signal(signal.SIGTERM, _request_stop)
    signal.signal(signal.SIGINT, _request_stop)


def _request_stop(signum: int, frame: object) -> None:
    global _STOP_REQUESTED
    _STOP_REQUESTED = True


def _blocked(reason: str) -> int:
    print(json.dumps({"status": "blocked", "reason": reason}, sort_keys=True), file=sys.stderr)
    return 2


def _write_json(path: str, payload: dict[str, Any]) -> None:
    target = Path(path).expanduser()
    issue = _output_path_issue(target)
    if issue:
        raise ValueError(f"output path {issue}")
    target.parent.mkdir(parents=True, exist_ok=True)
    issue = _output_path_issue(target)
    if issue:
        raise ValueError(f"output path {issue}")
    _write_text_no_follow(target, json.dumps(payload, sort_keys=True, indent=2) + "\n")


def _write_text_no_follow(path: Path, content: str) -> None:
    parent_fd = _open_dir_no_follow(path.parent)
    fd = -1
    try:
        flags = (
            os.O_WRONLY
            | os.O_CREAT
            | getattr(os, "O_CLOEXEC", 0)
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_NONBLOCK", 0)
        )
        fd = os.open(path.name, flags, 0o600, dir_fd=parent_fd)
        file_stat = os.fstat(fd)
        if not stat.S_ISREG(file_stat.st_mode) or file_stat.st_nlink != 1:
            raise ValueError("output path must be a regular non-hardlinked file")
        os.ftruncate(fd, 0)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            fd = -1
            handle.write(content)
    except OSError:
        raise ValueError("output path must be a regular file and must not be a symlink") from None
    finally:
        if fd >= 0:
            os.close(fd)
        os.close(parent_fd)


def _open_dir_no_follow(path: Path) -> int:
    directory = path.expanduser()
    if not directory.is_absolute():
        directory = Path.cwd() / directory
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_DIRECTORY", 0)
    nofollow_flags = flags | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(directory.anchor or "/", flags)
    try:
        for part in directory.parts[1:]:
            next_fd = os.open(part, nofollow_flags, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        return fd
    except OSError:
        os.close(fd)
        raise


def _validate_output_paths(paths: object) -> None:
    for label in ("health_path", "heartbeat_path"):
        target = Path(getattr(paths, label)).expanduser()
        issue = _output_path_issue(target)
        if issue:
            raise ValueError(f"{label} {issue}")


def _output_path_issue(path: Path) -> str | None:
    if path.exists() and path.is_dir():
        return "must be a file path"
    if path.is_symlink():
        return "must not be a symlink"
    if path.exists():
        try:
            leaf_stat = path.lstat()
        except OSError:
            return "could not be inspected"
        if not stat.S_ISREG(leaf_stat.st_mode):
            return "must be a regular file"
        if leaf_stat.st_nlink != 1:
            return "must not be a hardlink"
    for candidate in (path.parent, *path.parent.parents):
        if candidate.is_symlink():
            return "parent component must not be a symlink"
        if candidate.exists() and not candidate.is_dir():
            return "parent path must be a directory"
    return None


def _summary_json(paths: object, *, status: dict[str, Any], iterations: int) -> str:
    payload = {
        "status": status.get("status"),
        "mode": status.get("mode"),
        "tenant_id": getattr(paths, "tenant_id"),
        "run_id": getattr(paths, "run_id"),
        "runtime_dir": getattr(paths, "runtime_dir"),
        "journal_count": status.get("journal_count"),
        "journal_hash": status.get("journal_hash"),
        "state_hash": status.get("state_hash"),
        "iterations": iterations,
    }
    return json.dumps(payload, sort_keys=True, separators=(",", ":"))


if __name__ == "__main__":
    raise SystemExit(main())
