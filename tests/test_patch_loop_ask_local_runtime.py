from __future__ import annotations

import json
from pathlib import Path

import pytest

from patch_loop.store import default_patch_log_path


def test_public_api_exports() -> None:
    import patch_loop
    import patch_loop.ask_local_runtime as module

    exported = (
        "AskLocalRuntimePaths",
        "AskLocalRuntimeStatus",
        "build_ask_local_runtime_paths",
        "ask_local_runtime_status",
        "ask_local_runtime_json_schema",
    )
    for name in exported:
        assert getattr(patch_loop, name) is getattr(module, name)
        assert name in patch_loop.__all__

    assert patch_loop.ask_local_runtime_json_schema()["title"] == "AskLocalRuntime"


def test_build_paths_are_explicit_safe_and_do_not_create_dirs_by_default(tmp_path: Path) -> None:
    from patch_loop import build_ask_local_runtime_paths

    paths = build_ask_local_runtime_paths(
        "Local Dev",
        run_id="Run 01",
        base_dir=tmp_path,
        create=False,
    )

    assert paths.tenant_id == "local-dev"
    assert paths.run_id == "run-01"
    assert Path(paths.runtime_dir) == tmp_path / "local-dev" / "run-01"
    assert Path(paths.journal_path) == Path(paths.runtime_dir) / "journal.jsonl"
    assert Path(paths.health_path) == Path(paths.runtime_dir) / "health.json"
    assert Path(paths.rollback_snapshot_path) == Path(paths.runtime_dir) / "rollback_snapshot.json"
    assert Path(paths.heartbeat_path) == Path(paths.runtime_dir) / "heartbeat.json"
    assert Path(paths.controller_log_path) == Path(paths.runtime_dir) / "controller.log"
    assert paths.explicit_path_required is True
    assert paths.local_runtime_only is True
    assert paths.no_default_patch_log_write is True
    assert paths.no_runtime_switch is True
    assert paths.no_live_execution is True
    assert paths.no_service_restart is True
    assert not Path(paths.runtime_dir).exists()
    assert Path(paths.journal_path).resolve(strict=False) != default_patch_log_path().resolve(strict=False)


def test_build_paths_create_runtime_dir_only_when_requested(tmp_path: Path) -> None:
    from patch_loop import build_ask_local_runtime_paths

    paths = build_ask_local_runtime_paths("local-dev", run_id="abc", base_dir=tmp_path, create=True)

    assert Path(paths.runtime_dir).is_dir()
    assert not Path(paths.journal_path).exists()
    assert not Path(paths.health_path).exists()
    assert not Path(paths.heartbeat_path).exists()


def test_build_paths_rejects_symlinked_tenant_component_before_create(tmp_path: Path) -> None:
    from patch_loop import build_ask_local_runtime_paths

    base_dir = tmp_path / "runtime"
    base_dir.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (base_dir / "local-dev").symlink_to(outside, target_is_directory=True)

    with pytest.raises(ValueError, match="symlink"):
        build_ask_local_runtime_paths("local-dev", run_id="run-01", base_dir=base_dir, create=True)

    assert not (outside / "run-01").exists()


def test_runtime_status_ignores_symlinked_heartbeat_files(tmp_path: Path) -> None:
    from patch_loop import ask_local_runtime_status, build_ask_local_runtime_paths

    paths = build_ask_local_runtime_paths("local-dev", run_id="heartbeat-symlink", base_dir=tmp_path, create=True)
    external = tmp_path / "external-heartbeat.json"
    external.write_text(json.dumps({"status": "running", "pid": 999}), encoding="utf-8")
    Path(paths.heartbeat_path).symlink_to(external)

    status = ask_local_runtime_status(paths.journal_path, heartbeat_path=paths.heartbeat_path)

    assert status.status == "ready"
    assert status.heartbeat_status is None
    assert status.heartbeat_pid is None


def test_build_paths_requires_explicit_base_dir() -> None:
    from patch_loop import build_ask_local_runtime_paths

    with pytest.raises(ValueError, match="base_dir"):
        build_ask_local_runtime_paths("local-dev", run_id="abc")


def test_build_paths_rejects_relative_base_dir_before_create(tmp_path: Path, monkeypatch) -> None:
    from patch_loop import build_ask_local_runtime_paths

    monkeypatch.chdir(tmp_path)

    with pytest.raises(ValueError, match="absolute"):
        build_ask_local_runtime_paths("local-dev", run_id="abc", base_dir=Path("relative-runtime"), create=True)

    assert not (tmp_path / "relative-runtime").exists()


@pytest.mark.parametrize("tenant", ["", "   ", "../tenant", "tenant/child", "tenant\\child", ".", ".."])
def test_build_paths_reject_unsafe_tenant_ids(tmp_path: Path, tenant: str) -> None:
    from patch_loop import build_ask_local_runtime_paths

    with pytest.raises(ValueError, match="tenant_id"):
        build_ask_local_runtime_paths(tenant, run_id="safe", base_dir=tmp_path)


@pytest.mark.parametrize("run_id", ["", "   ", "../run", "run/child", "run\\child", ".", ".."])
def test_build_paths_reject_unsafe_run_ids(tmp_path: Path, run_id: str) -> None:
    from patch_loop import build_ask_local_runtime_paths

    with pytest.raises(ValueError, match="run_id"):
        build_ask_local_runtime_paths("local-dev", run_id=run_id, base_dir=tmp_path)


def test_runtime_status_loads_missing_explicit_journal_as_empty_projection(tmp_path: Path) -> None:
    from patch_loop import ask_local_runtime_status, build_ask_local_runtime_paths, load_primary_state

    paths = build_ask_local_runtime_paths("local-dev", run_id="empty", base_dir=tmp_path, create=True)
    status = ask_local_runtime_status(paths.journal_path, heartbeat_path=paths.heartbeat_path, mode="status_once", pid=123)
    snapshot = load_primary_state(paths.journal_path)

    assert status.status == "ready"
    assert status.mode == "status_once"
    assert status.pid == 123
    assert status.journal_path == paths.journal_path
    assert status.journal_exists is False
    assert status.journal_count == 0
    assert status.journal_hash == snapshot.journal_hash
    assert status.state_hash == snapshot.state_hash
    assert status.heartbeat_path == paths.heartbeat_path
    assert status.no_global_runtime_switch is True
    assert status.no_gateway_wiring is True
    assert status.no_run_agent_wiring is True
    assert status.no_model_tools_wiring is True
    assert status.no_service_restart is True
    assert status.no_live_tool_dispatch is True


def test_runtime_status_reads_existing_safe_heartbeat_summary(tmp_path: Path) -> None:
    from patch_loop import ask_local_runtime_status, build_ask_local_runtime_paths

    paths = build_ask_local_runtime_paths("local-dev", run_id="with-heartbeat", base_dir=tmp_path, create=True)
    Path(paths.heartbeat_path).write_text(
        json.dumps({"status": "running", "pid": 456, "raw": "must-not-copy"}),
        encoding="utf-8",
    )

    status = ask_local_runtime_status(paths.journal_path, heartbeat_path=paths.heartbeat_path)

    assert status.heartbeat_status == "running"
    assert status.heartbeat_pid == 456
    assert "raw" not in status.model_dump(mode="json")
