from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from hermes_constants import get_hermes_home

from .schema import Patch, PatchValidationError


def default_patch_log_path() -> Path:
    """Profile-aware default JSONL path for observational patch logs."""

    return get_hermes_home() / "patch_loop" / "patches.jsonl"


@dataclass(frozen=True)
class PatchSessionSummary:
    """Read-only summary of captured patches for one session."""

    session_id: str
    patch_count: int
    first_ts: str | None = None
    latest_ts: str | None = None
    conversation_count: int = 0
    tool_call_count: int = 0
    tool_result_count: int = 0
    verification_count: int = 0


def _count_path(patches: list[Patch], path: str) -> int:
    return sum(1 for patch in patches if patch.path == path)


def summarize_session_patches(session_id: str, patches: list[Patch]) -> PatchSessionSummary:
    """Summarize already-filtered patches without mutating or replaying tools."""

    return PatchSessionSummary(
        session_id=session_id,
        patch_count=len(patches),
        first_ts=patches[0].ts if patches else None,
        latest_ts=patches[-1].ts if patches else None,
        conversation_count=_count_path(patches, "/conversation_log/-"),
        tool_call_count=_count_path(patches, "/tool_calls/-"),
        tool_result_count=_count_path(patches, "/tool_results/-"),
        verification_count=_count_path(patches, "/verifications/-"),
    )


class JsonlPatchStore:
    """Append-only JSONL store for Patch records.

    The store intentionally exposes no mutation/deletion API. Compaction and
    snapshots can be added later without changing the first-slice append log.
    """

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path is not None else default_patch_log_path()

    def append(self, patch: Patch) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        record = json.dumps(patch.to_dict(), sort_keys=True, separators=(",", ":")) + "\n"
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(record)

    def extend(self, patches: Iterable[Patch]) -> None:
        for patch in patches:
            self.append(patch)

    def read_all(self) -> list[Patch]:
        if not self.path.exists():
            return []
        patches: list[Patch] = []
        with self.path.open("r", encoding="utf-8") as handle:
            for line_number, line in enumerate(handle, start=1):
                stripped = line.strip()
                if not stripped:
                    continue
                try:
                    payload = json.loads(stripped)
                    patches.append(Patch.from_dict(payload))
                except (json.JSONDecodeError, PatchValidationError) as exc:
                    raise PatchValidationError(
                        f"Invalid patch record in {self.path} at line {line_number}: {exc}"
                    ) from exc
        return patches

    def list_sessions(self) -> list[PatchSessionSummary]:
        """Return session summaries in first-seen order.

        Patches without a session_id are intentionally omitted; they remain
        visible through whole-log status/log/replay commands.
        """

        grouped: dict[str, list[Patch]] = {}
        for patch in self.read_all():
            if patch.session_id is None:
                continue
            grouped.setdefault(patch.session_id, []).append(patch)
        return [
            summarize_session_patches(session_id, patches)
            for session_id, patches in grouped.items()
        ]

    def latest_session_id(self) -> str | None:
        """Return the session_id from the latest captured session patch, if any."""

        for patch in reversed(self.read_all()):
            if patch.session_id:
                return patch.session_id
        return None

    def read_session(self, session_id: str) -> list[Patch]:
        """Return all patches for one session in append order."""

        return [patch for patch in self.read_all() if patch.session_id == session_id]

    def summarize_latest_session(self) -> PatchSessionSummary | None:
        """Return a summary for the latest session, if the log has session patches."""

        session_id = self.latest_session_id()
        if session_id is None:
            return None
        return summarize_session_patches(session_id, self.read_session(session_id))
