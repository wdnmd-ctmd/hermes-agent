from __future__ import annotations

from pathlib import Path
import os
import shutil

import pytest

pytest.importorskip("pydantic")

import patch_loop  # noqa: E402
import patch_loop.agent_foundry as agent_foundry_module  # noqa: E402
from patch_loop import (  # noqa: E402
    AgentBundleDraft,
    AgentBundleLifecycleState,
    FOUNDRY_INTAKES_REGION,
    FoundryIntakeDraft,
    PrimaryStateJournal,
    compile_agent_bundle_from_journal,
    foundry_intake_draft_to_patch,
    review_agent_bundle_artifact,
    summarize_agent_bundle_draft,
    write_agent_bundle_from_journal,
)

_TS = "2026-05-05T00:40:00Z"


def _draft(intake_id: str = "Narrative Radar") -> FoundryIntakeDraft:
    return FoundryIntakeDraft(
        intake_id=intake_id,
        title="Grok Narrative Radar Agent",
        requested_by="Leandro",
        purpose="confidential narrative intelligence workflow",
        scope=["monitor public narratives", "operator review only"],
        risk_notes=["read-only research", "no publishing", "no live tool dispatch"],
        created_ts=_TS,
        status="draft",
    )


def _journal_with_intake(tmp_path: Path, draft: FoundryIntakeDraft | None = None) -> Path:
    journal = tmp_path / "primary.jsonl"
    PrimaryStateJournal(journal).append(foundry_intake_draft_to_patch(draft or _draft(), ts=_TS, actor_id="foundry:uf2-test"))
    return journal


def test_public_agent_foundry_exports_and_schema() -> None:
    exported = (
        "AgentBundleDraft",
        "AgentBundleLifecycleState",
        "AgentBundleSummary",
        "AgentBundleCompileReport",
        "AgentBundleReviewCheck",
        "AgentBundleReviewReport",
        "agent_bundle_draft_json_schema",
        "agent_bundle_review_json_schema",
        "agent_bundle_summary_json_schema",
        "compile_agent_bundle_from_journal",
        "review_agent_bundle_artifact",
        "write_agent_bundle_from_journal",
        "summarize_agent_bundle_draft",
    )
    for name in exported:
        assert getattr(patch_loop, name) is getattr(agent_foundry_module, name)
        assert name in patch_loop.__all__

    schema = patch_loop.agent_bundle_draft_json_schema()
    assert schema["title"] == "AgentBundleDraft"
    assert "lifecycle_state" in schema["properties"]
    review_schema = patch_loop.agent_bundle_review_json_schema()
    assert review_schema["title"] == "AgentBundleReviewReport"
    assert "review_hash" in review_schema["properties"]


def test_review_agent_bundle_artifact_is_disabled_first_safe_and_deterministic(tmp_path: Path) -> None:
    journal = _journal_with_intake(tmp_path)
    bundle_path = tmp_path / "bundle-review.json"
    before_lines = journal.read_text(encoding="utf-8")
    assert write_agent_bundle_from_journal(journal, intake_id="narrative-radar", output_path=bundle_path, generated_at=_TS).status == "ready"

    first = review_agent_bundle_artifact(journal, bundle_path=bundle_path, intake_id="narrative-radar", generated_at=_TS)
    second = review_agent_bundle_artifact(journal, bundle_path=bundle_path, intake_id="narrative-radar", generated_at=_TS)
    rendered = first.model_dump_json()
    payload = first.model_dump(mode="json")

    assert first.status == "ready_for_operator_review"
    assert first.summary is not None
    assert first.summary.bundle_id == "agent-bundle-narrative-radar"
    assert first.summary.lifecycle_state == "installed_disabled"
    assert first.review_hash == second.review_hash
    assert len(first.review_hash) == 64
    assert first.operator_review_required is True
    assert first.no_journal_append is True
    assert first.no_runtime_install is True
    assert first.no_activation is True
    assert first.no_live_execution is True
    assert first.raw_payload_omitted_from_status is True
    assert payload["no_gateway_wiring"] is True
    assert payload["no_run_agent_wiring"] is True
    assert payload["no_model_tools_wiring"] is True
    assert payload["no_service_restart"] is True
    assert "no_service_restart" in rendered
    assert "runtime_restart_blocked" not in rendered
    assert {check.name for check in first.checks} >= {
        "bundle_hash_valid",
        "source_intake_hash_bound",
        "disabled_first_lifecycle",
        "read_only_tool_policy",
    }
    assert all(check.status == "passed" for check in first.checks)
    assert first.bundle is None
    assert "confidential narrative intelligence workflow" not in rendered
    assert "Grok Narrative Radar Agent" not in rendered
    assert "Leandro" not in rendered
    assert "monitor public narratives" not in rendered
    assert journal.read_text(encoding="utf-8") == before_lines


def test_review_agent_bundle_blocks_self_consistent_artifact_mutation_against_journal(tmp_path: Path) -> None:
    journal = _journal_with_intake(tmp_path)
    bundle_path = tmp_path / "bundle-review.json"
    assert write_agent_bundle_from_journal(journal, intake_id="narrative-radar", output_path=bundle_path, generated_at=_TS).status == "ready"
    payload = AgentBundleDraft.model_validate_json(bundle_path.read_text(encoding="utf-8")).model_dump(mode="json")
    payload["system_prompt"] = "mutated confidential narrative intelligence workflow"
    payload["bundle_hash"] = patch_loop.state_hash({key: value for key, value in payload.items() if key != "bundle_hash"})
    bundle_path.write_text(patch_loop.canonical_json(payload) + "\n", encoding="utf-8")

    report = review_agent_bundle_artifact(journal, bundle_path=bundle_path, intake_id="narrative-radar", generated_at=_TS)
    rendered = report.model_dump_json()

    assert report.status == "blocked"
    assert report.summary is None
    assert report.bundle is None
    assert any("journal-derived bundle mismatch" in blocker for blocker in report.blockers)
    assert "mutated confidential narrative intelligence workflow" not in rendered
    assert "confidential narrative intelligence workflow" not in rendered
    assert "Grok Narrative Radar Agent" not in rendered


def test_review_agent_bundle_blocks_self_consistent_generated_at_mutation(tmp_path: Path) -> None:
    journal = _journal_with_intake(tmp_path)
    bundle_path = tmp_path / "bundle-review.json"
    assert write_agent_bundle_from_journal(journal, intake_id="narrative-radar", output_path=bundle_path, generated_at=_TS).status == "ready"
    payload = AgentBundleDraft.model_validate_json(bundle_path.read_text(encoding="utf-8")).model_dump(mode="json")
    payload["generated_at"] = "2030-01-01T00:00:00Z"
    payload["bundle_hash"] = patch_loop.state_hash({key: value for key, value in payload.items() if key != "bundle_hash"})
    bundle_path.write_text(patch_loop.canonical_json(payload) + "\n", encoding="utf-8")

    report = review_agent_bundle_artifact(journal, bundle_path=bundle_path, intake_id="narrative-radar", generated_at=_TS)

    assert report.status == "blocked"
    assert any("journal-derived bundle mismatch" in blocker for blocker in report.blockers)


def test_review_hash_is_stable_across_paths_for_same_journal_and_bundle_content(tmp_path: Path) -> None:
    first_dir = tmp_path / "a"
    second_dir = tmp_path / "b"
    first_dir.mkdir()
    second_dir.mkdir()
    first_journal = _journal_with_intake(first_dir)
    first_bundle = first_dir / "bundle.json"
    assert write_agent_bundle_from_journal(first_journal, intake_id="narrative-radar", output_path=first_bundle, generated_at=_TS).status == "ready"
    second_journal = second_dir / "renamed-primary.jsonl"
    second_bundle = second_dir / "renamed-bundle.json"
    shutil.copyfile(first_journal, second_journal)
    shutil.copyfile(first_bundle, second_bundle)

    first = review_agent_bundle_artifact(first_journal, bundle_path=first_bundle, intake_id="narrative-radar", generated_at=_TS)
    second = review_agent_bundle_artifact(second_journal, bundle_path=second_bundle, intake_id="narrative-radar", generated_at=_TS)

    assert first.status == "ready_for_operator_review"
    assert second.status == "ready_for_operator_review"
    assert first.review_hash == second.review_hash


def test_review_agent_bundle_blocks_source_intake_hash_mismatch_without_payload_leak(tmp_path: Path) -> None:
    source_journal = _journal_with_intake(tmp_path, _draft("Narrative Radar"))
    bundle_path = tmp_path / "bundle-review.json"
    assert write_agent_bundle_from_journal(source_journal, intake_id="narrative-radar", output_path=bundle_path, generated_at=_TS).status == "ready"
    changed_journal = tmp_path / "changed-primary.jsonl"
    PrimaryStateJournal(changed_journal).append(
        foundry_intake_draft_to_patch(
            _draft("Narrative Radar").model_copy(update={"purpose": "different confidential purpose"}),
            ts=_TS,
            actor_id="foundry:uf3-test",
        )
    )

    report = review_agent_bundle_artifact(changed_journal, bundle_path=bundle_path, intake_id="narrative-radar", generated_at=_TS)
    rendered = report.model_dump_json()

    assert report.status == "blocked"
    assert report.summary is None
    assert report.bundle is None
    assert any("source intake hash mismatch" in blocker for blocker in report.blockers)
    assert "different confidential purpose" not in rendered
    assert "confidential narrative intelligence workflow" not in rendered
    assert "Grok Narrative Radar Agent" not in rendered
    assert "Leandro" not in rendered


def test_review_agent_bundle_blocks_malformed_artifact_without_validation_payload_leak(tmp_path: Path) -> None:
    journal = _journal_with_intake(tmp_path)
    bundle_path = tmp_path / "malformed-bundle.json"
    bundle_path.write_text(
        '{"bundle_id":"agent-bundle-narrative-radar","display_name":"Grok Narrative Radar Agent",'
        '"owner":"Leandro","purpose":"confidential narrative intelligence workflow",'
        '"lifecycle_state":"active","runtime_enabled":true}',
        encoding="utf-8",
    )

    report = review_agent_bundle_artifact(journal, bundle_path=bundle_path, intake_id="narrative-radar", generated_at=_TS)
    rendered = report.model_dump_json()

    assert report.status == "blocked"
    assert report.summary is None
    assert report.bundle is None
    assert report.blockers == ["invalid_bundle_artifact"]
    assert "confidential narrative intelligence workflow" not in rendered
    assert "Grok Narrative Radar Agent" not in rendered
    assert "Leandro" not in rendered


def test_write_agent_bundle_from_journal_is_disabled_first_and_deterministic(tmp_path: Path) -> None:
    journal = _journal_with_intake(tmp_path)
    first_path = tmp_path / "bundle-a.json"
    second_path = tmp_path / "bundle-b.json"

    first_report = write_agent_bundle_from_journal(journal, intake_id="narrative-radar", output_path=first_path, generated_at=_TS)
    second_report = write_agent_bundle_from_journal(journal, intake_id="narrative-radar", output_path=second_path, generated_at=_TS)
    first = AgentBundleDraft.model_validate_json(first_path.read_text(encoding="utf-8"))
    second = AgentBundleDraft.model_validate_json(second_path.read_text(encoding="utf-8"))

    assert first_report.status == "ready"
    assert first_report.bundle_path == str(first_path)
    assert first_report.bundle is None
    assert first == second
    assert first.bundle_id == "agent-bundle-narrative-radar"
    assert first.agent_id == "narrative-radar-agent"
    assert first.intake_id == "narrative-radar"
    assert first.lifecycle_state is AgentBundleLifecycleState.installed_disabled
    assert first.runtime_enabled is False
    assert first.activation_allowed is False
    assert first.installation_target == "disabled"
    assert first.metadata["disabled_first"] is True
    assert first.metadata["no_runtime_install"] is True
    assert first.metadata["no_activation"] is True
    assert first.metadata["no_gateway_wiring"] is True
    assert first.metadata["no_run_agent_wiring"] is True
    assert first.metadata["no_model_tools_wiring"] is True
    assert first.metadata["no_service_restart"] is True
    assert first.metadata["source_intake_hash"] == second.metadata["source_intake_hash"]
    assert len(first.bundle_hash) == 64
    assert first.bundle_hash == second.bundle_hash
    assert first.eval_suite["required"] is True
    assert first.guardrails
    assert first.handoff_contracts
    assert first.tool_scopes[0]["policy"] == "read_only"


def test_agent_bundle_summary_omits_raw_intake_payload_fields(tmp_path: Path) -> None:
    journal = _journal_with_intake(tmp_path, _draft("Secret Scout"))
    output_path = tmp_path / "secret-bundle.json"
    report = write_agent_bundle_from_journal(journal, intake_id="secret-scout", output_path=output_path, generated_at=_TS)
    bundle = AgentBundleDraft.model_validate_json(output_path.read_text(encoding="utf-8"))

    summary = summarize_agent_bundle_draft(bundle)
    payload = summary.model_dump(mode="json")
    rendered = summary.model_dump_json()

    assert payload["bundle_id"] == "agent-bundle-secret-scout"
    assert payload["intake_id"] == "secret-scout"
    assert payload["lifecycle_state"] == "installed_disabled"
    assert payload["runtime_enabled"] is False
    assert payload["activation_allowed"] is False
    assert payload["raw_payload_omitted"] is True
    assert "confidential narrative intelligence workflow" not in rendered
    assert "Grok Narrative Radar Agent" not in rendered
    assert "Leandro" not in rendered
    assert "monitor public narratives" not in rendered


def test_compile_agent_bundle_from_journal_requires_explicit_intake_and_does_not_append(tmp_path: Path) -> None:
    journal = _journal_with_intake(tmp_path)
    before_lines = journal.read_text(encoding="utf-8")

    report = compile_agent_bundle_from_journal(journal, intake_id="narrative-radar", generated_at=_TS)
    missing = compile_agent_bundle_from_journal(journal, intake_id="missing-intake", generated_at=_TS)

    assert report.status == "ready"
    assert report.bundle is None
    assert report.summary is not None
    assert report.summary.bundle_id == "agent-bundle-narrative-radar"
    assert report.summary.lifecycle_state == "installed_disabled"
    assert report.journal_count == 1
    assert report.explicit_journal_path_required is True
    assert report.no_journal_append is True
    assert report.no_runtime_install is True
    assert missing.status == "missing_intake"
    assert missing.bundle is None
    rendered = report.model_dump_json()
    assert "confidential narrative intelligence workflow" not in rendered
    assert "Grok Narrative Radar Agent" not in rendered
    assert "Leandro" not in rendered
    assert "monitor public narratives" not in rendered
    assert journal.read_text(encoding="utf-8") == before_lines


def test_write_agent_bundle_rejects_output_path_aliasing_source_journal(tmp_path: Path) -> None:
    journal = _journal_with_intake(tmp_path)
    before_lines = journal.read_text(encoding="utf-8")

    report = write_agent_bundle_from_journal(journal, intake_id="narrative-radar", output_path=journal, generated_at=_TS)

    assert report.status == "blocked"
    assert report.bundle_path is None
    assert any("source journal" in blocker for blocker in report.blockers)
    assert journal.read_text(encoding="utf-8") == before_lines


def test_write_agent_bundle_rejects_hardlinked_output_path_aliasing_source_journal(tmp_path: Path) -> None:
    journal = _journal_with_intake(tmp_path)
    hardlink = tmp_path / "bundle-hardlink.json"
    try:
        os.link(journal, hardlink)
    except OSError as exc:
        pytest.skip(f"hardlinks unavailable: {exc}")
    before_lines = journal.read_text(encoding="utf-8")

    report = write_agent_bundle_from_journal(journal, intake_id="narrative-radar", output_path=hardlink, generated_at=_TS)

    assert report.status == "blocked"
    assert report.bundle_path is None
    assert any("source journal" in blocker for blocker in report.blockers)
    assert journal.read_text(encoding="utf-8") == before_lines
    assert hardlink.read_text(encoding="utf-8") == before_lines


def test_write_agent_bundle_rejects_missing_output_parent_without_creating_dirs(tmp_path: Path) -> None:
    journal = _journal_with_intake(tmp_path)
    missing_parent = tmp_path / "missing" / "bundle.json"
    before_lines = journal.read_text(encoding="utf-8")

    report = write_agent_bundle_from_journal(journal, intake_id="narrative-radar", output_path=missing_parent, generated_at=_TS)

    assert report.status == "blocked"
    assert report.bundle_path is None
    assert any("parent directory must exist" in blocker for blocker in report.blockers)
    assert not missing_parent.parent.exists()
    assert journal.read_text(encoding="utf-8") == before_lines


def test_agent_bundle_model_rejects_active_or_runtime_enabled_states(tmp_path: Path) -> None:
    journal = _journal_with_intake(tmp_path)
    output_path = tmp_path / "bundle.json"
    report = write_agent_bundle_from_journal(journal, intake_id="narrative-radar", output_path=output_path, generated_at=_TS)
    assert report.status == "ready"
    bundle = AgentBundleDraft.model_validate_json(output_path.read_text(encoding="utf-8"))
    payload = bundle.model_dump(mode="json")

    payload["runtime_enabled"] = True
    with pytest.raises(ValueError):
        AgentBundleDraft.model_validate(payload)

    payload = bundle.model_dump(mode="json")
    payload["activation_allowed"] = True
    with pytest.raises(ValueError):
        AgentBundleDraft.model_validate(payload)

    payload = bundle.model_dump(mode="json")
    payload["lifecycle_state"] = "active"
    with pytest.raises(ValueError):
        AgentBundleDraft.model_validate(payload)


def test_agent_foundry_source_boundary_stays_disabled_first_and_local_only() -> None:
    source = Path("patch_loop/agent_foundry.py").read_text(encoding="utf-8")
    forbidden = [
        "subprocess",
        "requests",
        "socket",
        "run_agent",
        "model_tools",
        "import gateway",
        "from gateway",
        "service_restart",
        "restart_service",
        "consume_primary_state_write_intent",
        "PrimaryStateJournal(",
        ".append(",
        ".extend(",
        "default_patch_log_path",
    ]
    for literal in forbidden:
        assert literal not in source
