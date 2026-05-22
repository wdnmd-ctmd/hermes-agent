from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .schema_v0 import JsonPatchOp, PatchEnvelopeV0

FOUNDRY_INTAKES_REGION = "/foundry/intakes"

_SLUG_PARTS_RE = re.compile(r"[^a-z0-9]+")


def _normalize_intake_id(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("intake_id must be a string")
    raw = value.strip()
    if not raw:
        raise ValueError("intake_id must be non-empty")
    if "/" in raw or "\\" in raw or ".." in raw:
        raise ValueError("intake_id must be a JSON-pointer-safe slug")
    slug = _SLUG_PARTS_RE.sub("-", raw.lower()).strip("-")
    if not slug:
        raise ValueError("intake_id must contain an alphanumeric character")
    return slug


def _trim_non_empty(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("must be a string")
    trimmed = value.strip()
    if not trimmed:
        raise ValueError("must be non-empty")
    return trimmed


def _trim_non_empty_list(value: list[str]) -> list[str]:
    if not isinstance(value, list) or not value:
        raise ValueError("must be a non-empty list")
    return [_trim_non_empty(item) for item in value]


class FoundryIntakeDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    intake_id: str
    title: str
    requested_by: str
    purpose: str
    scope: list[str] = Field(min_length=1)
    risk_notes: list[str] = Field(min_length=1)
    created_ts: str
    status: Literal["draft"] = "draft"

    @field_validator("intake_id", mode="before")
    @classmethod
    def _validate_intake_id(cls, value: Any) -> str:
        return _normalize_intake_id(value)

    @field_validator("title", "requested_by", "purpose", "created_ts", mode="before")
    @classmethod
    def _validate_non_empty_string(cls, value: Any) -> str:
        return _trim_non_empty(value)

    @field_validator("scope", "risk_notes", mode="before")
    @classmethod
    def _validate_non_empty_string_list(cls, value: Any) -> list[str]:
        return _trim_non_empty_list(value)


def foundry_intake_draft_to_patch(
    draft: FoundryIntakeDraft | dict[str, Any],
    *,
    ts: str = "1970-01-01T00:00:00Z",
    actor_id: str = "foundry",
    session_id: str | None = None,
    run_id: str | None = None,
) -> PatchEnvelopeV0:
    normalized = draft if isinstance(draft, FoundryIntakeDraft) else FoundryIntakeDraft.model_validate(draft)
    draft_json = normalized.model_dump(mode="json")
    return PatchEnvelopeV0(
        id=f"foundry-intake-draft-{normalized.intake_id}",
        ts=ts,
        session_id=session_id,
        run_id=run_id,
        actor_id=actor_id,
        actor_type="foundry",
        source="patch_loop.foundry_intake",
        ops=[
            JsonPatchOp(
                op="add",
                path=f"{FOUNDRY_INTAKES_REGION}/{normalized.intake_id}",
                value=draft_json,
            )
        ],
        provenance={
            "foundry_intake_draft_only": True,
            "requires_controlled_consumer": True,
            "no_prompt_installation": True,
            "no_activation": True,
            "no_journal_append": True,
            "no_runtime_switch": True,
            "no_live_execution": True,
        },
        visibility="internal",
        sensitivity="low",
        confidence=1.0,
    )

def foundry_intake_draft_json_schema() -> dict[str, Any]:
    schema = FoundryIntakeDraft.model_json_schema()
    required = schema.setdefault("required", [])
    if "status" not in required:
        required.append("status")
    return schema


__all__ = [
    "FOUNDRY_INTAKES_REGION",
    "FoundryIntakeDraft",
    "foundry_intake_draft_json_schema",
    "foundry_intake_draft_to_patch",
]
