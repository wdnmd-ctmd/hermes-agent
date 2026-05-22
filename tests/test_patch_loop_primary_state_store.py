from __future__ import annotations

import inspect
import traceback
from pathlib import Path

import pytest

from patch_loop import (
    PatchEnvelopeV0,
    PrimaryStateJournal,
    PrimaryStateSnapshot,
    PrimaryStateStoreError,
    StateV0,
    fold_primary_state,
    load_primary_state,
    primary_state_fingerprint,
    primary_state_store_json_schema,
    snapshot_primary_state,
)
from patch_loop.canonical import canonical_json, sha256_hex, state_hash


def _envelope(
    record_id: str,
    ops: list[dict[str, object]],
    *,
    ts: str = "2026-05-02T00:00:00Z",
) -> PatchEnvelopeV0:
    return PatchEnvelopeV0(
        id=record_id,
        ts=ts,
        actor_id="assistant",
        actor_type="assistant",
        source="test",
        ops=ops,
        provenance={"origin": "unit-test"},
    )


def test_public_api_exports() -> None:
    import patch_loop
    import patch_loop.primary_state_store as module

    exported = (
        "PrimaryStateStoreError",
        "PrimaryStateSnapshot",
        "load_primary_state",
        "fold_primary_state",
        "snapshot_primary_state",
        "primary_state_fingerprint",
        "primary_state_store_json_schema",
    )

    for name in exported:
        assert getattr(patch_loop, name) is getattr(module, name)
        assert name in patch_loop.__all__

    assert primary_state_store_json_schema()["title"] == "PrimaryStateStore"


def test_fold_primary_state_is_deterministic_for_equivalent_dict_order() -> None:
    first = _envelope(
        "env-1",
        [{"op": "add", "path": "/metadata/foo", "value": {"a": 1, "b": 2}}],
    )
    equivalent = {
        "source": "test",
        "actor_type": "assistant",
        "actor_id": "assistant",
        "ts": "2026-05-02T00:00:01Z",
        "id": "env-2",
        "provenance": {"origin": "unit-test"},
        "ops": [
            {"value": {"b": 2, "a": 1}, "path": "/metadata/bar", "op": "add"},
        ],
    }

    state_a = fold_primary_state([first, equivalent])
    state_b = fold_primary_state([first.model_dump(mode="json"), dict(reversed(equivalent.items()))])

    assert isinstance(state_a, StateV0)
    assert state_a.metadata["foo"] == {"a": 1, "b": 2}
    assert state_a.metadata["bar"] == {"a": 1, "b": 2}
    assert primary_state_fingerprint(state_a) == primary_state_fingerprint(state_b)


def test_load_primary_state_reads_explicit_journal_and_returns_snapshot(tmp_path: Path) -> None:
    path = tmp_path / "primary.jsonl"
    records = [
        _envelope("env-1", [{"op": "add", "path": "/conversation_log/-", "value": {"content": "hi"}}]),
        _envelope("env-2", [{"op": "add", "path": "/metadata/foo", "value": "bar"}]),
    ]
    PrimaryStateJournal(path).extend(records)

    snapshot = load_primary_state(path)
    expected_journal_hash = sha256_hex(canonical_json([r.model_dump(mode="json") for r in records]))

    assert isinstance(snapshot, PrimaryStateSnapshot)
    assert snapshot.state.conversation_log == [{"content": "hi"}]
    assert snapshot.state.metadata["foo"] == "bar"
    assert snapshot.state_hash == state_hash(snapshot.state)
    assert snapshot.journal_hash == expected_journal_hash
    assert snapshot.envelope_count == 2
    assert snapshot.snapshot_id == f"primary-state:{expected_journal_hash}:{snapshot.state_hash}"
    assert snapshot.ts == "1970-01-01T00:00:00Z"
    assert snapshot.primary_state_store_only is True
    assert snapshot.read_only_projection is True
    assert snapshot.explicit_journal_path_required is True
    assert snapshot.no_default_patch_log_write is True
    assert snapshot.no_runtime_switch is True
    assert snapshot.no_live_execution is True


def test_repeated_loads_have_same_state_hash_and_fingerprint(tmp_path: Path) -> None:
    path = tmp_path / "primary.jsonl"
    PrimaryStateJournal(path).append(
        _envelope("env-1", [{"op": "add", "path": "/metadata/stable", "value": True}])
    )

    first = load_primary_state(path)
    second = load_primary_state(path)

    assert first.state_hash == second.state_hash
    assert primary_state_fingerprint(first.state) == primary_state_fingerprint(second.state)
    assert first.journal_hash == second.journal_hash


def test_invalid_jsonl_blocks_load_with_typed_error_context(tmp_path: Path) -> None:
    path = tmp_path / "primary.jsonl"
    path.write_text("{not-json}\n", encoding="utf-8")

    with pytest.raises(PrimaryStateStoreError) as excinfo:
        load_primary_state(path)

    assert excinfo.value.path == str(path)
    assert excinfo.value.line_number == 1
    assert str(path) in str(excinfo.value)
    assert "line 1" in str(excinfo.value)
    assert "not-json" not in str(excinfo.value)


def test_invalid_envelope_blocks_load_with_typed_error_context(tmp_path: Path) -> None:
    path = tmp_path / "primary.jsonl"
    path.write_text('{"id":"missing-fields"}\n', encoding="utf-8")

    with pytest.raises(PrimaryStateStoreError) as excinfo:
        load_primary_state(path)

    assert excinfo.value.path == str(path)
    assert excinfo.value.line_number == 1
    assert "missing-fields" not in str(excinfo.value)


def test_invalid_envelope_store_error_suppresses_raw_journal_exception_chain(
    tmp_path: Path,
) -> None:
    path = tmp_path / "primary.jsonl"
    path.write_text('{"id":"super-secret-token","payload":"super-secret-token"}\n', encoding="utf-8")

    with pytest.raises(PrimaryStateStoreError) as excinfo:
        load_primary_state(path)

    rendered = "".join(
        traceback.format_exception(
            type(excinfo.value),
            excinfo.value,
            excinfo.value.__traceback__,
        )
    )

    assert excinfo.value.path == str(path)
    assert excinfo.value.line_number == 1
    assert str(path) in str(excinfo.value)
    assert "line 1" in str(excinfo.value)
    assert excinfo.value.__cause__ is None
    assert excinfo.value.__suppress_context__ is True
    assert "super-secret-token" not in str(excinfo.value)
    assert "super-secret-token" not in rendered
    assert str(path) in rendered
    assert "line 1" in rendered


def test_invalid_envelope_fold_error_suppresses_raw_exception_chain() -> None:
    secret_value = "super" + "-secret-token"
    payload = {"id": secret_value, "payload": secret_value}

    with pytest.raises(PrimaryStateStoreError) as excinfo:
        fold_primary_state([payload])

    rendered = "".join(
        traceback.format_exception(
            type(excinfo.value),
            excinfo.value,
            excinfo.value.__traceback__,
        )
    )

    assert excinfo.value.__cause__ is None
    assert excinfo.value.__suppress_context__ is True
    assert "super-secret-token" not in str(excinfo.value)
    assert "super-secret-token" not in rendered


def test_replace_remove_and_test_follow_state_v0_semantics() -> None:
    records = [
        _envelope("env-1", [{"op": "add", "path": "/metadata/foo", "value": "old"}]),
        _envelope("env-2", [{"op": "replace", "path": "/metadata/foo", "value": "new"}]),
        _envelope("env-3", [{"op": "test", "path": "/metadata/foo", "value": "new"}]),
        _envelope("env-4", [{"op": "remove", "path": "/metadata/foo"}]),
    ]

    state = fold_primary_state(records)

    assert "foo" not in state.metadata
    assert state.meta.patch_count == 4
    assert state.metadata["legacy_patch_count"] == 4


def test_snapshot_primary_state_hashes_and_does_not_mutate_input() -> None:
    original = fold_primary_state(
        [_envelope("env-1", [{"op": "add", "path": "/metadata/foo", "value": {"a": 1}}])]
    )
    before = original.model_dump(mode="json")

    snapshot = snapshot_primary_state(
        original,
        snapshot_id="snap-1",
        ts="2026-05-02T00:00:00Z",
        journal_hash="journal-hash",
        envelope_count=1,
    )
    snapshot.state.metadata["foo"]["a"] = 2

    assert snapshot.snapshot_id == "snap-1"
    assert snapshot.ts == "2026-05-02T00:00:00Z"
    assert snapshot.journal_hash == "journal-hash"
    assert snapshot.envelope_count == 1
    assert snapshot.state_hash == state_hash(snapshot.state)
    assert snapshot.state_hash != state_hash(before)
    assert original.model_dump(mode="json") == before

    with pytest.raises(PrimaryStateStoreError):
        snapshot_primary_state(original, snapshot_id="", ts="2026-05-02T00:00:00Z")
    with pytest.raises(PrimaryStateStoreError):
        snapshot_primary_state(original, snapshot_id="snap-2", ts="")


def test_primary_state_snapshot_model_enforces_hash_and_safety_flags() -> None:
    state = fold_primary_state(
        [_envelope("env-1", [{"op": "add", "path": "/metadata/foo", "value": "bar"}])]
    )

    with pytest.raises(ValueError, match="Extra inputs are not permitted"):
        PrimaryStateSnapshot(
            snapshot_id="snap-bad-hash",
            ts="2026-05-02T00:00:00Z",
            state=state,
            state_hash="bad",
        )

    with pytest.raises(ValueError, match="safety flags must be true"):
        PrimaryStateSnapshot(
            snapshot_id="snap-bad-safety",
            ts="2026-05-02T00:00:00Z",
            state=state,
            no_runtime_switch=False,
        )


def test_primary_state_snapshot_computes_hash_after_nested_state_mutation() -> None:
    state = fold_primary_state(
        [_envelope("env-1", [{"op": "add", "path": "/metadata/foo", "value": {"a": 1}}])]
    )
    snapshot = PrimaryStateSnapshot(
        snapshot_id="snap-computed-hash",
        ts="2026-05-02T00:00:00Z",
        state=state,
    )
    old_hash = snapshot.state_hash

    snapshot.state.metadata["foo"]["a"] = 2

    assert old_hash != snapshot.state_hash
    assert snapshot.state_hash == state_hash(snapshot.state)
    assert snapshot.model_dump(mode="json")["state_hash"] == state_hash(snapshot.state)


def test_primary_state_fingerprint_accepts_dict_and_state_and_rejects_invalid_state() -> None:
    state = fold_primary_state(
        [_envelope("env-1", [{"op": "add", "path": "/metadata/foo", "value": "bar"}])]
    )
    state_dict = state.model_dump(mode="json")

    assert primary_state_fingerprint(state) == primary_state_fingerprint(state_dict)
    assert primary_state_fingerprint(state_dict) == primary_state_fingerprint(
        dict(reversed(state_dict.items()))
    )

    with pytest.raises(PrimaryStateStoreError):
        primary_state_fingerprint({"unknown": True})


def test_source_boundary_has_no_runtime_default_or_write_terms() -> None:
    import patch_loop.primary_state_store as module

    source = inspect.getsource(module).replace("no_runtime_switch", "")
    forbidden = (
        "run_agent",
        "model_tools",
        "gateway",
        "runtime_switch",
        "service_restart",
        "subprocess",
        "requests",
        "socket",
        "default_patch_log_path",
        "JsonlPatchStore",
        "append(",
        "open(",
        "write(",
    )

    for term in forbidden:
        assert term not in source
