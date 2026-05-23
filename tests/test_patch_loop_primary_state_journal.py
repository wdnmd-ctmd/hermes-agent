from __future__ import annotations

import json
import traceback
from pathlib import Path

import pytest

from patch_loop import (
    PrimaryStateJournal,
    PrimaryStateJournalAppendResult,
    PrimaryStateJournalPathError,
    PrimaryStateJournalRecordError,
    PatchEnvelopeV0,
    default_patch_log_path,
    primary_state_journal_json_schema,
)


def _envelope(record_id: str = "env-1") -> PatchEnvelopeV0:
    return PatchEnvelopeV0(
        id=record_id,
        ts="2026-05-02T00:00:00Z",
        actor_id="assistant",
        actor_type="assistant",
        source="test",
        ops=[{"op": "add", "path": "/conversation_log/-", "value": {"content": "ok"}}],
        provenance={"origin": "unit-test"},
    )


def test_constructor_requires_explicit_non_empty_path() -> None:
    with pytest.raises(PrimaryStateJournalPathError):
        PrimaryStateJournal(None)

    with pytest.raises(PrimaryStateJournalPathError):
        PrimaryStateJournal("")

    with pytest.raises(PrimaryStateJournalPathError):
        PrimaryStateJournal("   ")

    with pytest.raises(PrimaryStateJournalPathError):
        PrimaryStateJournal("relative-primary.jsonl")

    with pytest.raises(PrimaryStateJournalPathError):
        PrimaryStateJournal("~/primary.jsonl")

    with pytest.raises(PrimaryStateJournalPathError):
        PrimaryStateJournal(Path("/tmp") / ".." / "primary.jsonl")


def test_constructor_rejects_default_patch_log_and_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / ".hermes"))
    rejected = default_patch_log_path()

    with pytest.raises(PrimaryStateJournalPathError):
        PrimaryStateJournal(rejected)

    directory = tmp_path / "journal-dir"
    directory.mkdir()
    with pytest.raises(PrimaryStateJournalPathError):
        PrimaryStateJournal(directory)


def test_constructor_rejects_file_parent_and_symlink_target(tmp_path: Path) -> None:
    parent_file = tmp_path / "not-a-dir"
    parent_file.write_text("x", encoding="utf-8")
    with pytest.raises(PrimaryStateJournalPathError):
        PrimaryStateJournal(parent_file / "journal.jsonl")

    target = tmp_path / "target.jsonl"
    link = tmp_path / "link.jsonl"
    link.symlink_to(target)
    with pytest.raises(PrimaryStateJournalPathError):
        PrimaryStateJournal(link)


def test_append_validates_record_and_does_not_partially_write(tmp_path: Path) -> None:
    path = tmp_path / "primary.jsonl"
    journal = PrimaryStateJournal(path)

    with pytest.raises(PrimaryStateJournalRecordError):
        journal.append({"id": "missing-required-fields"})

    assert not path.exists()


def test_append_revalidates_mutated_envelope_instance_without_writing(tmp_path: Path) -> None:
    path = tmp_path / "primary.jsonl"
    envelope = _envelope("env-mutated")
    envelope.provenance["token"] = "super-secret-token"
    envelope.ops = []

    with pytest.raises(PrimaryStateJournalRecordError) as excinfo:
        PrimaryStateJournal(path).append(envelope)

    rendered = "".join(
        traceback.format_exception(
            type(excinfo.value),
            excinfo.value,
            excinfo.value.__traceback__,
        )
    )

    assert not path.exists()
    assert excinfo.value.__cause__ is None
    assert excinfo.value.__suppress_context__ is True
    assert "super-secret-token" not in str(excinfo.value)
    assert "super-secret-token" not in rendered


def test_append_rejects_path_replaced_with_symlink_without_writing_target(
    tmp_path: Path,
) -> None:
    path = tmp_path / "primary.jsonl"
    journal = PrimaryStateJournal(path)
    target = tmp_path / "target.jsonl"
    target.write_text("sentinel\n", encoding="utf-8")
    path.symlink_to(target)

    with pytest.raises(PrimaryStateJournalPathError):
        journal.append(_envelope("env-symlink"))

    assert target.read_text(encoding="utf-8") == "sentinel\n"


def test_read_and_count_reject_path_replaced_with_symlink_without_reading_target(
    tmp_path: Path,
) -> None:
    path = tmp_path / "primary.jsonl"
    journal = PrimaryStateJournal(path)
    target = tmp_path / "target.jsonl"
    target.write_text(
        json.dumps(
            _envelope("env-target").model_dump(mode="json"),
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n",
        encoding="utf-8",
    )
    path.symlink_to(target)

    with pytest.raises(PrimaryStateJournalPathError):
        journal.read_all()

    with pytest.raises(PrimaryStateJournalPathError):
        journal.count()


def test_operations_reject_parent_replaced_with_symlink(tmp_path: Path) -> None:
    parent = tmp_path / "journal-parent"
    parent.mkdir()
    path = parent / "primary.jsonl"
    journal = PrimaryStateJournal(path)

    linked_parent = tmp_path / "linked-parent"
    linked_parent.mkdir()
    target = linked_parent / "primary.jsonl"
    target.write_text("sentinel\n", encoding="utf-8")
    parent.rmdir()
    parent.symlink_to(linked_parent, target_is_directory=True)

    with pytest.raises(PrimaryStateJournalPathError):
        journal.append(_envelope("env-parent-symlink"))

    with pytest.raises(PrimaryStateJournalPathError):
        journal.read_all()

    assert target.read_text(encoding="utf-8") == "sentinel\n"


def test_read_all_rejects_leaf_symlink_swap_after_safety_check(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import patch_loop.primary_state_journal as module

    path = tmp_path / "primary.jsonl"
    original = _envelope("env-original")
    path.write_text(
        json.dumps(original.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
        + "\n",
        encoding="utf-8",
    )
    target = tmp_path / "target.jsonl"
    target.write_text(
        json.dumps(
            _envelope("env-target").model_dump(mode="json"),
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n",
        encoding="utf-8",
    )
    journal = PrimaryStateJournal(path)
    original_reject = module._reject_symlink_components
    swapped = False

    def swap_leaf_after_check(checked_path: Path) -> None:
        nonlocal swapped
        original_reject(checked_path)
        if Path(checked_path) == path and not swapped:
            swapped = True
            path.unlink()
            path.symlink_to(target)

    monkeypatch.setattr(module, "_reject_symlink_components", swap_leaf_after_check)

    with pytest.raises(PrimaryStateJournalPathError):
        journal.read_all()


def test_append_rejects_parent_symlink_swap_after_final_safety_check(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import patch_loop.primary_state_journal as module

    parent = tmp_path / "journal-parent"
    parent.mkdir()
    path = parent / "primary.jsonl"
    journal = PrimaryStateJournal(path)
    linked_parent = tmp_path / "linked-parent"
    linked_parent.mkdir()
    target = linked_parent / "primary.jsonl"
    target.write_text("sentinel\n", encoding="utf-8")
    original_reject = module._reject_symlink_components
    path_checks = 0

    def swap_parent_after_second_check(checked_path: Path) -> None:
        nonlocal path_checks
        original_reject(checked_path)
        if Path(checked_path) == path:
            path_checks += 1
        if path_checks == 2 and parent.exists() and not parent.is_symlink():
            parent.rmdir()
            parent.symlink_to(linked_parent, target_is_directory=True)

    monkeypatch.setattr(module, "_reject_symlink_components", swap_parent_after_second_check)

    with pytest.raises(PrimaryStateJournalPathError):
        journal.append(_envelope("env-parent-race"))

    assert target.read_text(encoding="utf-8") == "sentinel\n"


def test_read_all_rejects_intermediate_parent_symlink_swap_after_safety_check(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import patch_loop.primary_state_journal as module

    ancestor = tmp_path / "safe-ancestor"
    parent = ancestor / "journal-parent"
    parent.mkdir(parents=True)
    path = parent / "primary.jsonl"
    path.write_text(
        json.dumps(
            _envelope("env-original").model_dump(mode="json"),
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n",
        encoding="utf-8",
    )
    linked_ancestor = tmp_path / "linked-ancestor"
    linked_parent = linked_ancestor / "journal-parent"
    linked_parent.mkdir(parents=True)
    target = linked_parent / "primary.jsonl"
    target.write_text(
        json.dumps(
            _envelope("env-target").model_dump(mode="json"),
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n",
        encoding="utf-8",
    )
    journal = PrimaryStateJournal(path)
    original_reject = module._reject_symlink_components
    swapped = False

    def swap_ancestor_after_check(checked_path: Path) -> None:
        nonlocal swapped
        original_reject(checked_path)
        if Path(checked_path) == path and not swapped:
            swapped = True
            path.unlink()
            parent.rmdir()
            ancestor.rmdir()
            ancestor.symlink_to(linked_ancestor, target_is_directory=True)

    monkeypatch.setattr(module, "_reject_symlink_components", swap_ancestor_after_check)

    with pytest.raises(PrimaryStateJournalPathError):
        journal.read_all()


def test_append_rejects_intermediate_parent_symlink_swap_after_final_safety_check(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import patch_loop.primary_state_journal as module

    ancestor = tmp_path / "safe-ancestor"
    parent = ancestor / "journal-parent"
    parent.mkdir(parents=True)
    path = parent / "primary.jsonl"
    journal = PrimaryStateJournal(path)
    linked_ancestor = tmp_path / "linked-ancestor"
    linked_parent = linked_ancestor / "journal-parent"
    linked_parent.mkdir(parents=True)
    target = linked_parent / "primary.jsonl"
    target.write_text("sentinel\n", encoding="utf-8")
    original_reject = module._reject_symlink_components
    path_checks = 0

    def swap_ancestor_after_second_check(checked_path: Path) -> None:
        nonlocal path_checks
        original_reject(checked_path)
        if Path(checked_path) == path:
            path_checks += 1
        if path_checks == 2 and ancestor.exists() and not ancestor.is_symlink():
            parent.rmdir()
            ancestor.rmdir()
            ancestor.symlink_to(linked_ancestor, target_is_directory=True)

    monkeypatch.setattr(module, "_reject_symlink_components", swap_ancestor_after_second_check)

    with pytest.raises(PrimaryStateJournalPathError):
        journal.append(_envelope("env-intermediate-parent-race"))

    assert target.read_text(encoding="utf-8") == "sentinel\n"


def test_append_writes_one_canonical_json_line_per_record(tmp_path: Path) -> None:
    path = tmp_path / "primary.jsonl"
    envelope = _envelope("env-1")
    result = PrimaryStateJournal(path).append(envelope)

    assert isinstance(result, PrimaryStateJournalAppendResult)
    assert result.path == str(path)
    assert result.record_id == "env-1"
    assert result.line_number == 1
    assert result.record_hash
    assert result.primary_state_journal_only is True
    assert result.explicit_path_required is True
    assert result.append_only is True
    assert result.no_default_patch_log_write is True
    assert result.no_runtime_switch is True
    assert result.no_live_execution is True

    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    assert lines[0] == json.dumps(
        envelope.model_dump(mode="json"), sort_keys=True, separators=(",", ":")
    )


def test_read_all_missing_and_round_trips_records(tmp_path: Path) -> None:
    path = tmp_path / "primary.jsonl"
    journal = PrimaryStateJournal(path)

    assert journal.read_all() == []
    assert journal.count() == 0

    first = _envelope("env-1")
    second = _envelope("env-2")
    journal.append(first)
    journal.append(second.model_dump(mode="json"))

    assert journal.count() == 2
    assert journal.read_all() == [first, second]


def test_invalid_jsonl_read_has_line_number_and_path_context(tmp_path: Path) -> None:
    path = tmp_path / "primary.jsonl"
    first_line = json.dumps(
        _envelope("env-1").model_dump(mode="json"), sort_keys=True, separators=(",", ":")
    )
    path.write_text(f"{first_line}\n{{not-json}}\n", encoding="utf-8")

    with pytest.raises(PrimaryStateJournalRecordError) as excinfo:
        PrimaryStateJournal(path).read_all()

    assert excinfo.value.line_number == 2
    assert excinfo.value.path == str(path)
    assert str(path) in str(excinfo.value)
    assert "line 2" in str(excinfo.value)


def test_invalid_envelope_jsonl_read_has_line_number_and_path_context(tmp_path: Path) -> None:
    path = tmp_path / "primary.jsonl"
    path.write_text('{"id":"super-secret-token","payload":"super-secret-token"}\n', encoding="utf-8")

    with pytest.raises(PrimaryStateJournalRecordError) as excinfo:
        PrimaryStateJournal(path).read_all()

    rendered = "".join(
        traceback.format_exception(
            type(excinfo.value),
            excinfo.value,
            excinfo.value.__traceback__,
        )
    )

    assert excinfo.value.line_number == 1
    assert excinfo.value.path == str(path)
    assert excinfo.value.__cause__ is None
    assert excinfo.value.__suppress_context__ is True
    assert str(path) in str(excinfo.value)
    assert "line 1" in str(excinfo.value)
    assert "super-secret-token" not in str(excinfo.value)
    assert "super-secret-token" not in rendered


def test_append_only_api_has_no_obvious_mutation_methods(tmp_path: Path) -> None:
    journal = PrimaryStateJournal(tmp_path / "primary.jsonl")
    forbidden = ("delete", "update", "truncate", "replace", "clear", "remove")

    for name in forbidden:
        assert not hasattr(journal, name)
        assert not hasattr(PrimaryStateJournal, name)


def test_extend_appends_in_order_and_reports_line_numbers(tmp_path: Path) -> None:
    path = tmp_path / "primary.jsonl"
    journal = PrimaryStateJournal(path)

    results = journal.extend([_envelope("env-1"), _envelope("env-2"), _envelope("env-3")])

    assert [result.line_number for result in results] == [1, 2, 3]
    assert [result.record_id for result in results] == ["env-1", "env-2", "env-3"]
    assert [record.id for record in journal.read_all()] == ["env-1", "env-2", "env-3"]
    assert journal.count() == 3


def test_public_api_exports() -> None:
    import patch_loop
    import patch_loop.primary_state_journal as module

    assert patch_loop.PrimaryStateJournal is module.PrimaryStateJournal
    assert patch_loop.PrimaryStateJournalAppendResult is module.PrimaryStateJournalAppendResult
    assert patch_loop.PrimaryStateJournalPathError is module.PrimaryStateJournalPathError
    assert patch_loop.PrimaryStateJournalRecordError is module.PrimaryStateJournalRecordError
    assert "PrimaryStateJournal" in patch_loop.__all__
    assert "PrimaryStateJournalAppendResult" in patch_loop.__all__
    assert "PrimaryStateJournalPathError" in patch_loop.__all__
    assert "PrimaryStateJournalRecordError" in patch_loop.__all__
    assert "primary_state_journal_json_schema" in patch_loop.__all__
    assert primary_state_journal_json_schema()["title"] == "PrimaryStateJournal"


def test_source_boundary_has_no_runtime_activation_terms() -> None:
    source = Path("patch_loop/primary_state_journal.py").read_text(encoding="utf-8")
    forbidden = (
        "run_agent",
        "model_tools",
        "gateway",
        "service_restart",
        "subprocess",
        "requests",
        "socket",
        "JsonlPatchStore",
    )

    for term in forbidden:
        assert term not in source
    assert source.count("default_patch_log_path") <= 2
