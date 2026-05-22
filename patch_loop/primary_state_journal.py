from __future__ import annotations

import errno
import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from .schema_v0 import PatchEnvelopeV0, PatchEnvelopeV0ValidationError
from .store import default_patch_log_path


class PrimaryStateJournalError(Exception):
    """Base error for explicit primary state journal operations."""


class PrimaryStateJournalPathError(PrimaryStateJournalError):
    """Raised when a caller supplies an unsafe or implicit journal path."""


class PrimaryStateJournalRecordError(PrimaryStateJournalError):
    """Raised when a journal record cannot be validated or decoded."""

    def __init__(
        self,
        message: str,
        *,
        path: str | Path | None = None,
        line_number: int | None = None,
    ) -> None:
        super().__init__(message)
        self.path = str(path) if path is not None else None
        self.line_number = line_number


@dataclass(frozen=True)
class PrimaryStateJournalAppendResult:
    path: str
    record_id: str
    line_number: int
    record_hash: str | None = None
    primary_state_journal_only: bool = True
    explicit_path_required: bool = True
    append_only: bool = True
    no_default_patch_log_write: bool = True
    no_runtime_switch: bool = True
    no_live_execution: bool = True


def _resolve_for_comparison(path: Path) -> Path:
    return path.expanduser().resolve(strict=False)


def _reject_symlink_components(path: Path) -> None:
    expanded = path.expanduser()
    if expanded.is_symlink():
        raise PrimaryStateJournalPathError(f"journal path must not be a symlink: {expanded}")

    current = expanded.parent
    for candidate in (current, *current.parents):
        if candidate.is_symlink():
            raise PrimaryStateJournalPathError(
                f"journal path component must not be a symlink: {candidate}"
            )
        if candidate.exists() and not candidate.is_dir():
            raise PrimaryStateJournalPathError(
                f"journal parent path must be a directory: {candidate}"
            )


def _validate_path(path: str | Path | None) -> Path:
    if path is None:
        raise PrimaryStateJournalPathError("primary state journal requires an explicit path")
    if isinstance(path, str) and not path.strip():
        raise PrimaryStateJournalPathError("primary state journal path must be non-empty")

    journal_path = Path(path).expanduser()
    if not journal_path.is_absolute():
        raise PrimaryStateJournalPathError("primary state journal path must be absolute")
    if any(part in {".", ".."} for part in journal_path.parts):
        raise PrimaryStateJournalPathError(
            "primary state journal path must not contain traversal segments"
        )
    if journal_path.exists() and journal_path.is_dir():
        raise PrimaryStateJournalPathError(
            f"primary state journal path must be a file path: {journal_path}"
        )
    _reject_symlink_components(journal_path)

    if _resolve_for_comparison(journal_path) == _resolve_for_comparison(default_patch_log_path()):
        raise PrimaryStateJournalPathError(
            "primary state journal path must not equal the default patch log path"
        )
    return journal_path


def _coerce_envelope(record: PatchEnvelopeV0 | dict[str, Any], path: Path) -> PatchEnvelopeV0:
    if isinstance(record, PatchEnvelopeV0):
        payload = record.model_dump(mode="json")
    elif isinstance(record, dict):
        payload = record
    else:
        raise PrimaryStateJournalRecordError(f"invalid primary state journal record for {path}")

    try:
        return PatchEnvelopeV0.model_validate(payload)
    except PatchEnvelopeV0ValidationError:
        raise PrimaryStateJournalRecordError(
            f"invalid primary state journal record for {path}"
        ) from None


def _canonical_line(envelope: PatchEnvelopeV0) -> str:
    return json.dumps(
        envelope.model_dump(mode="json"), sort_keys=True, separators=(",", ":")
    ) + "\n"


def _append_line_no_follow(path: Path, line: str) -> None:
    """Append one canonical line while refusing symlink leaves when supported."""

    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
    if hasattr(os, "O_CLOEXEC"):
        flags |= os.O_CLOEXEC
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW

    parent_flags = os.O_RDONLY
    if hasattr(os, "O_DIRECTORY"):
        parent_flags |= os.O_DIRECTORY
    if hasattr(os, "O_CLOEXEC"):
        parent_flags |= os.O_CLOEXEC

    try:
        parent_fd = os.open(path.parent, parent_flags)
    except OSError as exc:
        if exc.errno in {errno.ENOTDIR, errno.ELOOP}:
            raise PrimaryStateJournalPathError(
                f"journal parent path must be a real directory: {path.parent}"
            ) from None
        raise
    try:
        try:
            fd = os.open(path.name, flags, 0o600, dir_fd=parent_fd)
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise PrimaryStateJournalPathError(f"journal path must not be a symlink: {path}") from None
            raise
    finally:
        os.close(parent_fd)

    with os.fdopen(fd, "a", encoding="utf-8") as handle:
        handle.write(line)
        handle.flush()
        try:
            os.fsync(handle.fileno())
        except OSError:
            pass


class PrimaryStateJournal:
    """Caller-supplied append-only JSONL journal for PatchEnvelopeV0 records."""

    def __init__(self, path: str | Path | None) -> None:
        self.path = _validate_path(path)

    def append(self, record: PatchEnvelopeV0 | dict[str, Any]) -> PrimaryStateJournalAppendResult:
        self._ensure_path_safe()
        envelope = _coerce_envelope(record, self.path)
        line = _canonical_line(envelope)
        line_number = self._line_count() + 1

        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._ensure_path_safe()
        _append_line_no_follow(self.path, line)

        return PrimaryStateJournalAppendResult(
            path=str(self.path),
            record_id=envelope.id,
            line_number=line_number,
            record_hash=hashlib.sha256(line.encode("utf-8")).hexdigest(),
        )

    def extend(
        self, records: Iterable[PatchEnvelopeV0 | dict[str, Any]]
    ) -> list[PrimaryStateJournalAppendResult]:
        return [self.append(record) for record in records]

    def read_all(self) -> list[PatchEnvelopeV0]:
        self._ensure_path_safe()
        if not self.path.exists():
            return []

        records: list[PatchEnvelopeV0] = []
        with self.path.open("r", encoding="utf-8") as handle:
            for line_number, line in enumerate(handle, start=1):
                stripped = line.strip()
                if not stripped:
                    continue
                try:
                    payload = json.loads(stripped)
                except json.JSONDecodeError:
                    raise PrimaryStateJournalRecordError(
                        f"invalid primary state journal JSON in {self.path} at line {line_number}",
                        path=self.path,
                        line_number=line_number,
                    ) from None
                try:
                    records.append(PatchEnvelopeV0.model_validate(payload))
                except PatchEnvelopeV0ValidationError:
                    raise PrimaryStateJournalRecordError(
                        f"invalid primary state journal record in {self.path} at line {line_number}",
                        path=self.path,
                        line_number=line_number,
                    ) from None
        return records

    def count(self) -> int:
        return len(self.read_all())

    def _line_count(self) -> int:
        if not self.path.exists():
            return 0
        with self.path.open("r", encoding="utf-8") as handle:
            return sum(1 for _ in handle)

    def _ensure_path_safe(self) -> None:
        if self.path.exists() and self.path.is_dir():
            raise PrimaryStateJournalPathError(
                f"primary state journal path must be a file path: {self.path}"
            )
        _reject_symlink_components(self.path)


def primary_state_journal_json_schema() -> dict[str, Any]:
    return {
        "title": "PrimaryStateJournal",
        "type": "object",
        "description": "Explicit-path append-only JSONL journal for PatchEnvelopeV0 records.",
        "properties": {
            "record": PatchEnvelopeV0.model_json_schema(),
            "safety": {
                "type": "object",
                "properties": {
                    "primary_state_journal_only": {"const": True},
                    "explicit_path_required": {"const": True},
                    "append_only": {"const": True},
                    "no_default_patch_log_write": {"const": True},
                    "no_runtime_switch": {"const": True},
                    "no_live_execution": {"const": True},
                },
            },
        },
    }
