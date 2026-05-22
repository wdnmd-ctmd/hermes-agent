from __future__ import annotations

import importlib.util
import inspect
import json
import os
from pathlib import Path

_SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "run_ask_local_observer.py"


def _load_script_module():
    spec = importlib.util.spec_from_file_location("run_ask_local_observer", _SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_status_once_writes_health_and_heartbeat_without_creating_journal(tmp_path: Path, capsys) -> None:
    module = _load_script_module()

    exit_code = module.main(
        [
            "--mode",
            "status-once",
            "--tenant",
            "Local Dev",
            "--run-id",
            "Run 01",
            "--base-dir",
            str(tmp_path),
        ]
    )
    captured = capsys.readouterr()
    summary = json.loads(captured.out)
    runtime_dir = tmp_path / "local-dev" / "run-01"
    health_path = runtime_dir / "health.json"
    heartbeat_path = runtime_dir / "heartbeat.json"
    journal_path = runtime_dir / "journal.jsonl"
    health = json.loads(health_path.read_text(encoding="utf-8"))
    heartbeat = json.loads(heartbeat_path.read_text(encoding="utf-8"))

    assert exit_code == 0
    assert summary["status"] == "ready"
    assert summary["mode"] == "status_once"
    assert summary["tenant_id"] == "local-dev"
    assert summary["run_id"] == "run-01"
    assert summary["journal_count"] == 0
    assert health["status"] == "ready"
    assert health["mode"] == "status_once"
    assert health["journal_count"] == 0
    assert health["no_global_runtime_switch"] is True
    assert health["no_live_tool_dispatch"] is True
    assert heartbeat == health
    assert not journal_path.exists()


def test_heartbeat_mode_respects_max_iterations_and_updates_heartbeat(tmp_path: Path, capsys) -> None:
    module = _load_script_module()

    exit_code = module.main(
        [
            "--mode",
            "heartbeat",
            "--tenant",
            "local-dev",
            "--run-id",
            "loop",
            "--base-dir",
            str(tmp_path),
            "--interval",
            "0",
            "--max-iterations",
            "2",
        ]
    )
    captured = capsys.readouterr()
    summary = json.loads(captured.out)
    runtime_dir = tmp_path / "local-dev" / "loop"
    heartbeat = json.loads((runtime_dir / "heartbeat.json").read_text(encoding="utf-8"))
    health = json.loads((runtime_dir / "health.json").read_text(encoding="utf-8"))

    assert exit_code == 0
    assert summary["status"] == "stopped"
    assert summary["iterations"] == 2
    assert heartbeat["status"] == "stopped"
    assert heartbeat["mode"] == "read_only_observer"
    assert heartbeat["journal_count"] == 0
    assert health["mode"] == "read_only_observer"
    assert health["journal_count"] == 0


def test_cli_rejects_unsafe_ids_before_writing_files(tmp_path: Path) -> None:
    module = _load_script_module()
    baseline_files = {path for path in tmp_path.rglob("*")}

    exit_code = module.main(
        [
            "--mode",
            "status-once",
            "--tenant",
            "../bad",
            "--run-id",
            "safe",
            "--base-dir",
            str(tmp_path),
        ]
    )

    assert exit_code == 2
    assert {path for path in tmp_path.rglob("*")} == baseline_files


def test_cli_requires_explicit_base_dir_before_writing_files(capsys) -> None:
    module = _load_script_module()

    exit_code = module.main(["--mode", "status-once", "--tenant", "local-dev", "--run-id", "safe"])
    captured = capsys.readouterr()

    assert exit_code == 2
    assert "base_dir" in captured.err


def test_cli_rejects_relative_base_dir_before_writing_files(tmp_path: Path, monkeypatch, capsys) -> None:
    module = _load_script_module()
    monkeypatch.chdir(tmp_path)

    exit_code = module.main(
        [
            "--mode",
            "status-once",
            "--tenant",
            "local-dev",
            "--run-id",
            "safe",
            "--base-dir",
            "relative-runtime",
        ]
    )
    captured = capsys.readouterr()

    assert exit_code == 2
    assert "absolute" in captured.err
    assert not (tmp_path / "relative-runtime").exists()


def test_cli_rejects_symlink_status_path_before_overwrite(tmp_path: Path) -> None:
    module = _load_script_module()
    runtime_dir = tmp_path / "local-dev" / "symlink-attack"
    runtime_dir.mkdir(parents=True)
    target = tmp_path / "outside-health-target.json"
    target.write_text("do-not-overwrite", encoding="utf-8")
    (runtime_dir / "health.json").symlink_to(target)

    exit_code = module.main(
        [
            "--mode",
            "status-once",
            "--tenant",
            "local-dev",
            "--run-id",
            "symlink-attack",
            "--base-dir",
            str(tmp_path),
        ]
    )

    assert exit_code == 2
    assert target.read_text(encoding="utf-8") == "do-not-overwrite"


def test_cli_rejects_hardlinked_status_path_before_overwrite(tmp_path: Path) -> None:
    module = _load_script_module()
    runtime_dir = tmp_path / "local-dev" / "hardlink-attack"
    runtime_dir.mkdir(parents=True)
    target = tmp_path / "outside-health-target.json"
    target.write_text("do-not-overwrite", encoding="utf-8")
    os.link(target, runtime_dir / "health.json")

    exit_code = module.main(
        [
            "--mode",
            "status-once",
            "--tenant",
            "local-dev",
            "--run-id",
            "hardlink-attack",
            "--base-dir",
            str(tmp_path),
        ]
    )

    assert exit_code == 2
    assert target.read_text(encoding="utf-8") == "do-not-overwrite"


def test_output_path_issue_rejects_non_regular_leaf(tmp_path: Path) -> None:
    module = _load_script_module()
    fifo_path = tmp_path / "health.json"
    os.mkfifo(fifo_path)

    assert module._output_path_issue(fifo_path) == "must be a regular file"


def test_main_blocks_if_output_write_fails_after_validation(tmp_path: Path, monkeypatch, capsys) -> None:
    module = _load_script_module()

    def fail_write(path: str, payload: dict[str, object]) -> None:
        raise ValueError("output path must not be a symlink")

    monkeypatch.setattr(module, "_write_json", fail_write)

    exit_code = module.main(
        [
            "--mode",
            "status-once",
            "--tenant",
            "local-dev",
            "--run-id",
            "write-fails",
            "--base-dir",
            str(tmp_path),
        ]
    )
    captured = capsys.readouterr()

    assert exit_code == 2
    assert json.loads(captured.err)["status"] == "blocked"


def test_write_json_rejects_leaf_symlink_swap_after_precheck(tmp_path: Path, monkeypatch) -> None:
    module = _load_script_module()
    output_path = tmp_path / "health.json"
    target = tmp_path / "outside-health-target.json"
    target.write_text("do-not-overwrite", encoding="utf-8")

    swapped = False

    def swap_to_symlink(path: Path) -> None:
        nonlocal swapped
        if not swapped:
            output_path.symlink_to(target)
            swapped = True
        return None

    monkeypatch.setattr(module, "_output_path_issue", swap_to_symlink)

    try:
        module._write_json(str(output_path), {"status": "ready"})
    except ValueError as exc:
        assert "symlink" in str(exc) or "output path" in str(exc)
    else:  # pragma: no cover - explicit failure branch
        raise AssertionError("_write_json followed a symlink swapped after precheck")

    assert target.read_text(encoding="utf-8") == "do-not-overwrite"


def test_static_boundary_no_process_spawn_or_runtime_wiring() -> None:
    module = _load_script_module()
    source = inspect.getsource(module)

    forbidden_snippets = [
        "subprocess",
        "os.system",
        "shell=True",
        "requests",
        "socket",
        "nohup",
        "disown",
        "background=True",
        "default_patch_log_path",
        "run_agent",
        "model_tools",
        "service_restart(",
        "restart_service(",
        "global_interception",
        ".append(",
        ".extend(",
    ]
    for snippet in forbidden_snippets:
        assert snippet not in source
