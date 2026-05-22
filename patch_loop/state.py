from __future__ import annotations

from copy import deepcopy
from typing import Any, Iterable

from .schema import Patch


class HarnessState(dict[str, Any]):
    """Folded shadow state reconstructed from an ordered patch stream."""


STATE_REGIONS = (
    "conversation_log",
    "tool_calls",
    "tool_results",
    "verifications",
    "memory",
    "skills",
    "todos",
    "metadata",
)


class PatchApplyError(ValueError):
    """Raised when a well-formed patch cannot be applied to a state object."""


def default_state() -> HarnessState:
    return HarnessState(
        {
            "conversation_log": [],
            "tool_calls": [],
            "tool_results": [],
            "verifications": [],
            "memory": {},
            "skills": {},
            "todos": [],
            "metadata": {"patch_count": 0},
        }
    )


def _decode_pointer(path: str) -> list[str]:
    if path == "":
        raise PatchApplyError("Empty path is not supported; use an absolute path like '/foo/bar'")
    if not path.startswith("/"):
        raise PatchApplyError(f"Invalid path {path!r}; expected absolute JSON pointer")
    tokens: list[str] = []
    for raw_part in path.split("/")[1:]:
        index = 0
        while True:
            tilde_index = raw_part.find("~", index)
            if tilde_index == -1:
                break
            if tilde_index + 1 >= len(raw_part) or raw_part[tilde_index + 1] not in {"0", "1"}:
                raise PatchApplyError(
                    f"Invalid JSON pointer escape in path {path!r}; only '~0' and '~1' are supported"
                )
            index = tilde_index + 2
        tokens.append(raw_part.replace("~1", "/").replace("~0", "~"))
    return tokens


def _array_index(token: str, length: int, *, allow_end: bool) -> int:
    try:
        index = int(token)
    except ValueError as exc:
        raise PatchApplyError(f"Expected array index, got {token!r}") from exc
    upper = length if allow_end else length - 1
    if index < 0 or index > upper:
        raise PatchApplyError(f"Array index {index} out of range for length {length}")
    return index


def _resolve_parent(state: Any, tokens: list[str]) -> tuple[Any, str]:
    if not tokens:
        raise PatchApplyError("Cannot apply patch to document root in this harness")
    current = state
    for token in tokens[:-1]:
        if isinstance(current, dict):
            if token not in current:
                raise PatchApplyError(f"Path segment {token!r} does not exist")
            current = current[token]
        elif isinstance(current, list):
            if token == "-":
                raise PatchApplyError("Append token '-' is only valid as the final path segment")
            current = current[_array_index(token, len(current), allow_end=False)]
        else:
            raise PatchApplyError(f"Cannot descend into non-container at segment {token!r}")
    return current, tokens[-1]


def apply_patch(state: dict[str, Any], patch: Patch) -> dict[str, Any]:
    """Apply one patch to state in-place and return the same state.

    Supports a minimal JSON Patch subset: add, replace, remove, object keys,
    array numeric indexes, and array append via '/-'.
    """

    parent, token = _resolve_parent(state, _decode_pointer(patch.path))

    if isinstance(parent, dict):
        if token == "-":
            raise PatchApplyError("Append token '-' only works with arrays")
        if patch.op == "add":
            parent[token] = deepcopy(patch.value)
        elif patch.op == "replace":
            if token not in parent:
                raise PatchApplyError(f"Cannot replace missing path {patch.path!r}")
            parent[token] = deepcopy(patch.value)
        elif patch.op == "remove":
            if token not in parent:
                raise PatchApplyError(f"Cannot remove missing path {patch.path!r}")
            del parent[token]
    elif isinstance(parent, list):
        if token == "-":
            if patch.op != "add":
                raise PatchApplyError("Append token '-' only works with add")
            parent.append(deepcopy(patch.value))
        elif patch.op == "add":
            parent.insert(_array_index(token, len(parent), allow_end=True), deepcopy(patch.value))
        elif patch.op == "replace":
            parent[_array_index(token, len(parent), allow_end=False)] = deepcopy(patch.value)
        elif patch.op == "remove":
            del parent[_array_index(token, len(parent), allow_end=False)]
    else:
        raise PatchApplyError(f"Cannot apply patch below non-container path {patch.path!r}")

    metadata = state.get("metadata")
    if isinstance(metadata, dict):
        metadata["patch_count"] = int(metadata.get("patch_count", 0)) + 1
    return state


def replay(patches: Iterable[Patch], initial_state: dict[str, Any] | None = None) -> HarnessState:
    return fold_state(patches, initial_state)


def fold_state(patches: Iterable[Patch], initial_state: dict[str, Any] | None = None) -> HarnessState:
    state = default_state() if initial_state is None else HarnessState(deepcopy(initial_state))
    for patch in patches:
        apply_patch(state, patch)
    return state
