from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Any, Iterable

from pydantic import BaseModel, ConfigDict, ValidationError, computed_field, model_validator

from .canonical import canonical_json, sha256_hex, state_hash
from .primary_state_journal import (
    PrimaryStateJournal,
    PrimaryStateJournalError,
    PrimaryStateJournalRecordError,
)
from .schema_v0 import PatchEnvelopeV0, PatchEnvelopeV0ValidationError
from .state_v0 import StateV0, fold_state_v0

_STABLE_SNAPSHOT_TS = "1970-01-01T00:00:00Z"


class PrimaryStateStoreError(Exception):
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


class PrimaryStateSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    snapshot_id: str
    ts: str
    state: StateV0
    journal_hash: str | None = None
    envelope_count: int | None = None
    primary_state_store_only: bool = True
    read_only_projection: bool = True
    explicit_journal_path_required: bool = True
    no_default_patch_log_write: bool = True
    no_runtime_switch: bool = True
    no_live_execution: bool = True

    @computed_field
    @property
    def state_hash(self) -> str:
        return state_hash(self.state)

    @model_validator(mode="after")
    def _validate_snapshot(self) -> PrimaryStateSnapshot:
        if not self.snapshot_id:
            raise ValueError("snapshot_id must be non-empty")
        if not self.ts:
            raise ValueError("ts must be non-empty")
        if self.envelope_count is not None and self.envelope_count < 0:
            raise ValueError("envelope_count must be non-negative when provided")
        if not all(
            (
                self.primary_state_store_only,
                self.read_only_projection,
                self.explicit_journal_path_required,
                self.no_default_patch_log_write,
                self.no_runtime_switch,
                self.no_live_execution,
            )
        ):
            raise ValueError("primary state snapshot safety flags must be true")
        return self


def _store_error_from_journal(exc: PrimaryStateJournalError) -> PrimaryStateStoreError:
    path = getattr(exc, "path", None)
    line_number = getattr(exc, "line_number", None)
    if line_number is not None and path is not None:
        message = f"primary state store could not load {path} at line {line_number}"
    elif path is not None:
        message = f"primary state store could not load {path}"
    else:
        message = "primary state store could not load journal"
    return PrimaryStateStoreError(message, path=path, line_number=line_number)


def _coerce_state(state: StateV0 | dict[str, Any]) -> StateV0:
    try:
        if isinstance(state, StateV0):
            return StateV0.model_validate(state.model_dump(mode="python"))
        return StateV0.model_validate(deepcopy(state))
    except (TypeError, ValueError, ValidationError):
        raise PrimaryStateStoreError("invalid primary state snapshot state") from None


def _coerce_envelopes(envelopes: Iterable[PatchEnvelopeV0 | dict[str, Any]]) -> list[PatchEnvelopeV0]:
    records: list[PatchEnvelopeV0] = []
    for record in envelopes:
        try:
            if isinstance(record, PatchEnvelopeV0):
                payload = record.model_dump(mode="json")
            elif isinstance(record, dict):
                payload = record
            else:
                raise TypeError(f"expected PatchEnvelopeV0 or dict, got {type(record).__name__}")
            records += [PatchEnvelopeV0.model_validate(payload)]
        except (TypeError, ValueError, PatchEnvelopeV0ValidationError):
            raise PrimaryStateStoreError("invalid primary state envelope") from None
    return records


def _journal_hash(envelopes: Iterable[PatchEnvelopeV0]) -> str:
    return sha256_hex(canonical_json([envelope.model_dump(mode="json") for envelope in envelopes]))


def fold_primary_state(envelopes: Iterable[PatchEnvelopeV0 | dict[str, Any]]) -> StateV0:
    records = _coerce_envelopes(envelopes)
    try:
        return fold_state_v0(records)
    except (TypeError, ValueError, ValidationError):
        raise PrimaryStateStoreError("could not fold primary state envelopes") from None


def primary_state_fingerprint(state: StateV0 | dict[str, Any]) -> str:
    return state_hash(_coerce_state(state))


def snapshot_primary_state(
    state: StateV0 | dict[str, Any],
    *,
    snapshot_id: str,
    ts: str,
    journal_hash: str | None = None,
    envelope_count: int | None = None,
) -> PrimaryStateSnapshot:
    if not isinstance(snapshot_id, str) or not snapshot_id:
        raise PrimaryStateStoreError("primary state snapshot_id must be non-empty")
    if not isinstance(ts, str) or not ts:
        raise PrimaryStateStoreError("primary state snapshot ts must be non-empty")

    snapshot_state = _coerce_state(state)
    try:
        return PrimaryStateSnapshot(
            snapshot_id=snapshot_id,
            ts=ts,
            state=snapshot_state,
            journal_hash=journal_hash,
            envelope_count=envelope_count,
        )
    except (TypeError, ValueError, ValidationError):
        raise PrimaryStateStoreError("could not create primary state snapshot") from None


def load_primary_state(journal_path: str | Path) -> PrimaryStateSnapshot:
    try:
        journal = PrimaryStateJournal(journal_path)
        records = journal.read_all()
    except PrimaryStateJournalRecordError as exc:
        raise _store_error_from_journal(exc) from None
    except PrimaryStateJournalError as exc:
        raise _store_error_from_journal(exc) from None

    folded = fold_primary_state(records)
    digest = _journal_hash(records)
    fingerprint = primary_state_fingerprint(folded)
    return snapshot_primary_state(
        folded,
        snapshot_id=f"primary-state:{digest}:{fingerprint}",
        ts=_STABLE_SNAPSHOT_TS,
        journal_hash=digest,
        envelope_count=len(records),
    )


def primary_state_store_json_schema() -> dict[str, Any]:
    schema = PrimaryStateSnapshot.model_json_schema(mode="serialization")
    safety = {
        "type": "object",
        "properties": {
            "primary_state_store_only": {"const": True},
            "read_only_projection": {"const": True},
            "explicit_journal_path_required": {"const": True},
            "no_default_patch_log_write": {"const": True},
            "no_runtime_switch": {"const": True},
            "no_live_execution": {"const": True},
        },
    }
    return {
        "title": "PrimaryStateStore",
        "type": "object",
        "description": "Explicit-path primary state replay projection.",
        "properties": {
            "snapshot": schema,
            "record": PatchEnvelopeV0.model_json_schema(),
            "safety": safety,
        },
    }
