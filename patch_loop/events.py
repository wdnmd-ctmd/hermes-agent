from __future__ import annotations

from typing import Any

from .schema import Patch


def user_message_patch(session_id: str | None, content: str, *, source: str = "patch_loop.observer") -> Patch:
    return Patch(
        session_id=session_id,
        source=source,
        op="add",
        path="/conversation_log/-",
        value={"role": "user", "content": content},
    )


def assistant_message_patch(session_id: str | None, content: str, *, source: str = "patch_loop.observer") -> Patch:
    return Patch(
        session_id=session_id,
        source=source,
        op="add",
        path="/conversation_log/-",
        value={"role": "assistant", "content": content},
    )


def tool_call_patch(
    session_id: str | None,
    call_id: str,
    name: str,
    arguments: dict[str, Any] | None = None,
    *,
    source: str = "patch_loop.observer",
) -> Patch:
    return Patch(
        session_id=session_id,
        source=source,
        op="add",
        path="/tool_calls/-",
        value={"call_id": call_id, "name": name, "arguments": arguments or {}},
    )


def tool_result_patch(
    session_id: str | None,
    call_id: str,
    result: Any,
    *,
    source: str = "patch_loop.observer",
) -> Patch:
    return Patch(
        session_id=session_id,
        source=source,
        op="add",
        path="/tool_results/-",
        value={"call_id": call_id, "result": result},
    )


def verification_result_patch(
    session_id: str | None,
    name: str,
    status: str,
    details: dict[str, Any] | None = None,
    *,
    source: str = "patch_loop.observer",
) -> Patch:
    return Patch(
        session_id=session_id,
        source=source,
        op="add",
        path="/verifications/-",
        value={"name": name, "status": status, "details": details or {}},
    )
