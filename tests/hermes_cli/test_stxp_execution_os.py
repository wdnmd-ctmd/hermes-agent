import argparse
from datetime import datetime, timezone
import json
from pathlib import Path

import pytest

from hermes_cli.stxp_execution_os import (
    ARMY_SOULS,
    BLOCKED_FALLBACK_LABELS,
    SAFE_PHASE0_POLICY,
    army_soul_markdown,
    build_army_swarm_workers,
    evaluate_workspace_contract,
    recommended_swarm_command,
    recommended_swarm_worker_args,
    required_label_payloads,
)
from hermes_cli.stxp_dispatch import (
    PROJECT_POLICY_ENABLED,
    PROJECT_POLICY_NEEDS_MAP,
    READINESS_AUTO,
    READINESS_PROJECT_MAP,
    READINESS_REVIEW_ONLY,
    READINESS_SCRUM,
    build_project_routes,
    dry_run_dispatch,
    normalize_linear_connection_payload,
    route_project,
)
from hermes_cli import stxp_linear_bootstrap
from hermes_cli.stxp_evidence import (
    DispatchRunEvidence,
    plan_dispatch_end,
    plan_dispatch_start,
    render_blocker,
    render_developer_handoff,
    render_dispatch_end,
    render_dispatch_start,
    upsert_issue_comment,
)
from hermes_cli.stxp_review import (
    evidence_marker,
    plan_review_gate,
    render_review_approval,
    render_review_rejection,
    risk_class_from_labels,
    scan_review_queue,
)
from hermes_cli.stxp_reporting import (
    build_escalations,
    deliver_slack_digest,
    plan_project_channel_routes,
    plan_slack_digest,
    recommended_project_channel,
    render_slack_payload,
    run_scheduler_tick,
)
from hermes_cli.stxp_metrics import compute_autonomy_metrics, plan_rollout
from hermes_cli.stxp_runners import build_runner_plan
from hermes_cli.stxp_readiness_apply import apply_readiness_labels, build_readiness_apply_plan
from hermes_cli.stxp_activation import (
    ActivationConfig,
    build_activation_request,
    build_scheduler_cron_jobs,
    plan_activation,
    render_activation_request_markdown,
)
from hermes_cli.stxp_completion_audit import PHASE_ISSUES, audit_completion
from hermes_cli.stxp_cron_install import (
    MANAGED_MARKER,
    apply_cron_install_plan,
    build_cron_install_plan,
)


CURRENT_STXP_STATES = [
    "Backlog",
    "Todo",
    "In Progress",
    "In Review",
    "Done",
    "Canceled",
    "Duplicate",
]

CURRENT_CORE_LABELS = [
    "bot:linear-ops",
    "bot:scrum-master",
    "blocked",
    "blocked-on-human",
    "waiting-on-client",
    "needs-review",
]


def test_workspace_contract_detects_missing_blocked_state_with_fallback():
    report = evaluate_workspace_contract(
        workflow_states=CURRENT_STXP_STATES,
        labels=CURRENT_CORE_LABELS,
    )

    assert report["team"] == "STXP"
    assert report["blocked_state_present"] is False
    assert "Blocked" in report["missing_states"]
    assert report["blocked_fallback_ready"] is False
    assert report["missing_blocked_fallback_labels"] == ["blocked-on-client"]
    assert "blocked-on-client" in BLOCKED_FALLBACK_LABELS


def test_workspace_contract_lists_readiness_dispatch_review_and_risk_labels():
    missing = evaluate_workspace_contract(
        workflow_states=CURRENT_STXP_STATES,
        labels=CURRENT_CORE_LABELS,
    )["missing_labels"]

    assert "ready:auto-dispatch" in missing
    assert "automation-paused" in missing
    assert "bot:codex-builder" in missing
    assert "bot:reviewer" in missing
    assert "blocked-on-client" in missing
    assert "dispatch:running" in missing
    assert "review:approved-by-agent" in missing
    assert "risk:production" in missing
    assert "scrum-audited:done-verified" in missing
    assert required_label_payloads()[0]["name"] == "bot:linear-ops"


def test_phase0_policy_is_safe_by_default():
    allowed, reason = SAFE_PHASE0_POLICY.allows_dispatch(
        project="HERMES",
        runner="stxp-codex-builder",
        dry_run=False,
    )

    assert allowed is False
    assert "kill switch" in reason
    assert SAFE_PHASE0_POLICY.allow_worker_done_transition is False
    assert SAFE_PHASE0_POLICY.require_review_gate is True

    dry_allowed, dry_reason = SAFE_PHASE0_POLICY.allows_dispatch(
        project="HERMES",
        runner="stxp-codex-builder",
        dry_run=True,
    )
    assert dry_allowed is True
    assert "dry-run" in dry_reason


def test_army_souls_encode_worker_and_reviewer_boundaries():
    souls = {soul.profile: soul for soul in ARMY_SOULS}

    assert souls["stxp-codex-builder"].may_implement is True
    assert souls["stxp-codex-builder"].may_transition_done is False
    assert souls["stxp-reviewer"].may_review is True
    assert souls["stxp-reviewer"].may_transition_done is True
    assert all(
        soul.may_review or not soul.may_transition_done
        for soul in ARMY_SOULS
    )


def test_soul_markdown_is_explicit_about_linear_authority():
    rendered = army_soul_markdown("stxp-reviewer")

    assert "May review: true" in rendered
    assert "May transition to Done: true" in rendered
    assert "reviewing own implementation" in rendered


def test_build_army_swarm_workers_excludes_done_reviewer_gate():
    workers = build_army_swarm_workers()
    profiles = {worker.profile for worker in workers}

    assert "stxp-linear-ops" in profiles
    assert "stxp-codex-builder" in profiles
    assert "stxp-product-builder" in profiles
    assert "stxp-reviewer" not in profiles
    assert all("## Linear authority" in worker.body for worker in workers)


def test_unknown_soul_raises_key_error():
    with pytest.raises(KeyError):
        army_soul_markdown("not-a-real-profile")


def test_recommended_swarm_command_is_safe_and_review_gated():
    worker_args = recommended_swarm_worker_args()
    command = recommended_swarm_command()

    assert any(arg.startswith("stxp-codex-builder:") for arg in worker_args)
    assert all("stxp-reviewer:" not in arg for arg in worker_args)
    assert "--verifier stxp-reviewer" in command
    assert "--synthesizer stxp-linear-ops" in command
    assert "stxp-global-agent-execution-os" in command


def test_stxp_contract_cli_outputs_snapshot_report(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))

    from hermes_cli import kanban as kanban_cli

    root = argparse.ArgumentParser()
    subparsers = root.add_subparsers(dest="command")
    kanban_cli.build_parser(subparsers)
    ns = root.parse_args(["kanban", "stxp-contract", "--json"])

    assert kanban_cli.kanban_command(ns) == 0
    out = json.loads(capsys.readouterr().out)

    assert out["team"] == "STXP"
    assert out["input_source"] == "verified_snapshot"
    assert out["safe_phase0_policy"]["dry_run_only"] is True
    assert out["missing_states"] == []
    assert out["missing_labels"] == []
    assert out["blocked_state_present"] is True
    assert out["blocked_fallback_ready"] is True
    assert out["swarm"]["dry_run_only"] is True
    assert "--verifier stxp-reviewer" in out["swarm"]["command"]


def test_project_routing_extracts_linear_runtime_metadata():
    projects = [
        {
            "id": "p1",
            "name": "Pet n GO",
            "summary": "Repo: dagagoagent/petngo-web (https://github.com/dagagoagent/petngo-web)",
            "description": (
                "Repo/carpeta local: /Users/dagago/projects/clients/PetNGo; ultimo commit abc123\n"
                "Deploy Vercel detectado: Vercel project: petngo-web\n"
                "Supabase detectado: supabase/config.toml presente"
            ),
            "status": {"name": "In Progress", "type": "started"},
            "initiatives": [{"name": "Clientes"}],
            "lead": {"name": "Diego Garza"},
        },
        {
            "id": "p2",
            "name": "OSSIS",
            "summary": "Carpeta local pendiente de confirmar",
            "description": "Repo/carpeta local: Pendiente de confirmar",
            "status": {"name": "Planned", "type": "planned"},
        },
        {
            "id": "p3",
            "name": "GitHub Only",
            "summary": "Repo: dagagoagent/github-only (https://github.com/dagagoagent/github-only)",
            "status": {"name": "In Progress", "type": "started"},
        },
        {
            "id": "p4",
            "name": "String Active",
            "summary": "Repo/carpeta local: /Users/dagago/projects/string-active",
            "status": "In Progress",
        },
        {
            "id": "p5",
            "name": "Comma Metadata",
            "summary": "Repo/carpeta local: /Users/dagago/projects/comma-path, ultimo commit abc123",
            "status": {"name": "In Progress", "type": "started"},
        },
        {
            "id": "p6",
            "name": "Parenthetical Metadata",
            "summary": "Repo/carpeta local: /Users/dagago/projects/parenthetical (confirmed)",
            "status": {"name": "In Progress", "type": "started"},
        },
    ]

    routes = build_project_routes(projects)

    assert routes["Pet n GO"].policy == PROJECT_POLICY_ENABLED
    assert routes["Pet n GO"].repo_paths == ("/Users/dagago/projects/clients/PetNGo",)
    assert routes["Pet n GO"].github_repos == ("dagagoagent/petngo-web",)
    assert routes["Pet n GO"].vercel_projects == ("petngo-web",)
    assert routes["Pet n GO"].supabase_refs == ("present-unknown-ref",)
    assert routes["Pet n GO"].slack_channel is None
    assert routes["OSSIS"].policy == PROJECT_POLICY_NEEDS_MAP
    assert routes["GitHub Only"].policy == PROJECT_POLICY_NEEDS_MAP
    assert routes["GitHub Only"].github_repos == ("dagagoagent/github-only",)
    assert routes["GitHub Only"].missing == ("repo_path",)
    assert routes["String Active"].policy == PROJECT_POLICY_ENABLED
    assert routes["String Active"].repo_paths == ("/Users/dagago/projects/string-active",)
    assert routes["Comma Metadata"].policy == PROJECT_POLICY_ENABLED
    assert routes["Comma Metadata"].repo_paths == ("/Users/dagago/projects/comma-path",)
    assert routes["Parenthetical Metadata"].policy == PROJECT_POLICY_ENABLED
    assert routes["Parenthetical Metadata"].repo_paths == ("/Users/dagago/projects/parenthetical",)


def test_project_routing_extracts_only_explicit_valid_slack_channels():
    routes = build_project_routes(
        [
            {
                "id": "p1",
                "name": "HERMES",
                "summary": "Repo/carpeta local: /Users/dagago/.hermes/hermes-agent\nSlack channel: #stxp-hermes",
                "status": {"name": "In Progress", "type": "started"},
            },
            {
                "id": "p2",
                "name": "False hashtag",
                "summary": "Repo/carpeta local: /Users/dagago/projects/example\nTracking #20 and #16 in notes",
                "status": {"name": "In Progress", "type": "started"},
            },
        ]
    )

    assert routes["HERMES"].slack_channel == "#stxp-hermes"
    assert routes["False hashtag"].slack_channel is None


def test_readiness_classifier_and_dispatch_dry_run_are_review_gated():
    projects = [
        {
            "id": "p1",
            "name": "HERMES",
            "summary": "Repo/carpeta local: /Users/dagago/.hermes/hermes-agent",
            "status": {"name": "In Progress", "type": "started"},
        },
        {
            "id": "p0",
            "name": "[ops] Daily Sweep",
            "summary": "Linear-only operations board",
            "status": {"name": "In Progress", "type": "started"},
        },
        {
            "id": "p2",
            "name": "Unknown",
            "description": "",
            "status": {"name": "Backlog", "type": "backlog"},
        },
    ]
    issues = [
        {
            "id": "STXP-500",
            "title": "Implement dispatcher dry-run",
            "description": "## Purpose\nBuild it.\n\n## Deliverables\n- Tests\n\n## Acceptance Criteria\n- Works",
            "status": {"name": "Todo", "type": "unstarted"},
            "priority": {"value": 2},
            "project": "HERMES",
            "labels": [],
            "updatedAt": "2026-05-21T00:00:00+00:00",
        },
        {
            "id": "STXP-501",
            "title": "Needs vague cleanup",
            "description": "Do better",
            "status": {"name": "Todo", "type": "unstarted"},
            "priority": {"value": 3},
            "project": "HERMES",
            "labels": [],
        },
        {
            "id": "STXP-502",
            "title": "Review completed worker",
            "description": "Worker evidence exists",
            "status": {"name": "In Review", "type": "started"},
            "priority": {"value": 2},
            "project": "HERMES",
            "labels": [],
        },
        {
            "id": "STXP-503",
            "title": "Missing project mapping",
            "description": "## Purpose\nBuild it.\n\n## Deliverables\n- Tests\n\n## Acceptance Criteria\n- Works",
            "status": {"name": "Todo", "type": "unstarted"},
            "priority": {"value": 2},
            "project": "Unknown",
            "labels": [],
        },
        {
            "id": "STXP-504",
            "title": "Client-facing UI polish",
            "description": "## Purpose\nImprove UI.\n\n## Deliverables\n- Mobile polish\n\n## Acceptance Criteria\n- Works on mobile",
            "status": {"name": "Todo", "type": "unstarted"},
            "priority": {"value": 3},
            "project": "HERMES",
            "labels": [],
        },
        {
            "id": "STXP-505",
            "title": "Needs customer approval",
            "description": "## Purpose\nWait for customer approval.\n\n## Deliverables\n- Approval\n\n## Acceptance Criteria\n- Approved",
            "status": {"name": "Todo", "type": "unstarted"},
            "priority": {"value": 3},
            "project": "HERMES",
            "labels": [],
        },
        {
            "id": "STXP-506",
            "title": "Well formed ops cleanup",
            "description": "## Purpose\nClean the board.\n\n## Deliverables\n- Linear update\n\n## Acceptance Criteria\n- Done",
            "status": {"name": "Todo", "type": "unstarted"},
            "priority": {"value": 2},
            "project": "[ops] Daily Sweep",
            "labels": [],
        },
        {
            "id": "STXP-507",
            "title": "Paused review",
            "description": "Worker evidence exists",
            "status": {"name": "In Review", "type": "started"},
            "priority": {"value": 2},
            "project": "HERMES",
            "labels": ["automation-paused"],
        },
        {
            "id": "STXP-508",
            "title": "Blocked review",
            "description": "Worker evidence exists",
            "status": {"name": "In Review", "type": "started"},
            "priority": {"value": 2},
            "project": "HERMES",
            "labels": ["blocked-on-human"],
        },
        {
            "id": "STXP-509",
            "title": "Blocked workflow without label",
            "description": "## Purpose\nBuild it.\n\n## Deliverables\n- Tests\n\n## Acceptance Criteria\n- Works",
            "status": {"name": "Blocked", "type": "started"},
            "priority": {"value": 2},
            "project": "HERMES",
            "labels": [],
        },
        {
            "id": "STXP-510",
            "title": "Already running worker",
            "description": "## Purpose\nBuild it.\n\n## Deliverables\n- Tests\n\n## Acceptance Criteria\n- Works",
            "status": {"name": "Todo", "type": "unstarted"},
            "priority": {"value": 2},
            "project": "HERMES",
            "labels": ["dispatch:running"],
        },
        {
            "id": "STXP-511",
            "title": "Finished worker waiting for review",
            "description": "Worker evidence exists",
            "status": {"name": "In Review", "type": "started"},
            "priority": {"value": 2},
            "project": "HERMES",
            "labels": ["dispatch:queued"],
        },
        {
            "id": "STXP-512",
            "title": "Manual active work",
            "description": "## Purpose\nBuild it.\n\n## Deliverables\n- Tests\n\n## Acceptance Criteria\n- Works",
            "status": {"name": "In Progress", "type": "started"},
            "priority": {"value": 2},
            "project": "HERMES",
            "labels": [],
        },
        {
            "id": "STXP-513",
            "title": "Failed previous worker",
            "description": "## Purpose\nBuild it.\n\n## Deliverables\n- Tests\n\n## Acceptance Criteria\n- Works",
            "status": {"name": "Todo", "type": "unstarted"},
            "priority": {"value": 2},
            "project": "HERMES",
            "labels": ["dispatch:failed"],
        },
        {
            "id": "STXP-514",
            "title": "No comment automation",
            "description": "## Purpose\nBuild it.\n\n## Deliverables\n- Tests\n\n## Acceptance Criteria\n- Works",
            "status": {"name": "Todo", "type": "unstarted"},
            "priority": {"value": 2},
            "project": "HERMES",
            "labels": ["no-autocomment"],
        },
    ]

    report = dry_run_dispatch(projects=projects, issues=issues).as_dict()
    plans = {item["issue_id"]: item for item in report["issues"]}

    assert plans["STXP-500"]["readiness_label"] == READINESS_AUTO
    assert plans["STXP-500"]["runner_profile"] == "stxp-codex-builder"
    assert plans["STXP-500"]["updated_at"] == "2026-05-21T00:00:00+00:00"
    assert plans["STXP-501"]["readiness_label"] == READINESS_SCRUM
    assert plans["STXP-502"]["readiness_label"] == READINESS_REVIEW_ONLY
    assert plans["STXP-502"]["runner_profile"] == "stxp-reviewer"
    assert plans["STXP-503"]["readiness_label"] == READINESS_PROJECT_MAP
    assert plans["STXP-504"]["readiness_label"] == READINESS_AUTO
    assert plans["STXP-504"]["runner_profile"] == "stxp-product-builder"
    assert "risk:client-facing" in plans["STXP-504"]["risk_labels"]
    assert plans["STXP-505"]["readiness_label"] == "ready:needs-human"
    assert plans["STXP-506"]["readiness_label"] == "ready:needs-human"
    assert "project policy is no-code" in plans["STXP-506"]["reasons"]
    assert plans["STXP-507"]["readiness_label"] == "ready:needs-human"
    assert "kill-switch label present" in plans["STXP-507"]["reasons"]
    assert plans["STXP-508"]["readiness_label"] == "ready:needs-human"
    assert "blocker label present" in plans["STXP-508"]["reasons"]
    assert plans["STXP-509"]["readiness_label"] == "ready:needs-human"
    assert "blocked workflow state" in plans["STXP-509"]["reasons"]
    assert plans["STXP-510"]["readiness_label"] == "ready:needs-human"
    assert "dispatch lifecycle label present" in plans["STXP-510"]["reasons"]
    assert plans["STXP-511"]["readiness_label"] == "ready:needs-human"
    assert "dispatch lifecycle label present" in plans["STXP-511"]["reasons"]
    assert plans["STXP-512"]["readiness_label"] == "ready:needs-human"
    assert "issue already in progress" in plans["STXP-512"]["reasons"]
    assert plans["STXP-513"]["readiness_label"] == "dispatch:failed"
    assert "dispatch failed label present" in plans["STXP-513"]["reasons"]
    assert plans["STXP-514"]["readiness_label"] == "ready:needs-human"
    assert "kill-switch label present" in plans["STXP-514"]["reasons"]
    assert [item["issue_id"] for item in report["queue"]] == ["STXP-502", "STXP-500", "STXP-504"]


def test_project_route_does_not_match_hold_inside_stakeholders():
    route = route_project(
        {
            "id": "p1",
            "name": "HERMES",
            "description": "Stakeholders: Diego\nRepo/carpeta local: /Users/dagago/.hermes/hermes-agent",
            "status": {"name": "In Progress", "type": "started"},
        }
    )

    assert route.policy == PROJECT_POLICY_ENABLED
    assert "project text contains blocked/paused signal" not in route.reasons


def test_web_implementation_ticket_stays_on_builder_route():
    report = dry_run_dispatch(
        projects=[
            {
                "id": "p1",
                "name": "HERMES",
                "summary": "Repo/carpeta local: /Users/dagago/.hermes/hermes-agent",
                "status": {"name": "In Progress", "type": "started"},
            }
        ],
        issues=[
            {
                "id": "STXP-515",
                "title": "Build web dashboard",
                "description": (
                    "## Purpose\nBuild the web dashboard.\n\n"
                    "## Deliverables\n- Dashboard page\n\n"
                    "## Acceptance Criteria\n- Renders in browser"
                ),
                "status": {"name": "Todo", "type": "unstarted"},
                "priority": {"value": 2},
                "project": "HERMES",
                "labels": [],
            }
        ],
    ).as_dict()
    plan = report["issues"][0]

    assert plan["readiness_label"] == READINESS_AUTO
    assert plan["runner_profile"] == "stxp-product-builder"


def test_current_latest_implementation_words_do_not_force_research_route():
    report = dry_run_dispatch(
        projects=[
            {
                "id": "p1",
                "name": "HERMES",
                "summary": "Repo/carpeta local: /Users/dagago/.hermes/hermes-agent",
                "status": {"name": "In Progress", "type": "started"},
            }
        ],
        issues=[
            {
                "id": "STXP-518",
                "title": "Fix current dashboard with latest copy",
                "description": (
                    "## Purpose\nFix the current dashboard with latest approved copy.\n\n"
                    "## Deliverables\n- Dashboard patch\n\n"
                    "## Acceptance Criteria\n- Works"
                ),
                "status": {"name": "Todo", "type": "unstarted"},
                "priority": {"value": 2},
                "project": "HERMES",
                "labels": [],
            }
        ],
    ).as_dict()

    plan = report["issues"][0]

    assert plan["readiness_label"] == READINESS_AUTO
    assert plan["runner_profile"] == "stxp-product-builder"


def test_dispatch_lifecycle_labels_win_before_review_queue():
    report = dry_run_dispatch(
        projects=[
            {
                "id": "p1",
                "name": "HERMES",
                "summary": "Repo/carpeta local: /Users/dagago/.hermes/hermes-agent",
                "status": {"name": "In Progress", "type": "started"},
            }
        ],
        issues=[
            {
                "id": "STXP-516",
                "title": "Failed in review",
                "description": "## Purpose\nBuild it.\n\n## Deliverables\n- Tests\n\n## Acceptance Criteria\n- Works",
                "status": {"name": "In Review", "type": "started"},
                "priority": {"value": 2},
                "project": "HERMES",
                "labels": ["dispatch:failed"],
            },
            {
                "id": "STXP-517",
                "title": "Still running in review",
                "description": "## Purpose\nBuild it.\n\n## Deliverables\n- Tests\n\n## Acceptance Criteria\n- Works",
                "status": {"name": "In Review", "type": "started"},
                "priority": {"value": 2},
                "project": "HERMES",
                "labels": ["dispatch:running"],
            },
        ],
    ).as_dict()
    plans = {item["issue_id"]: item for item in report["issues"]}

    assert plans["STXP-516"]["readiness_label"] == "dispatch:failed"
    assert "failed dispatch must be triaged before requeue" in plans["STXP-516"]["stop_conditions"]
    assert plans["STXP-517"]["readiness_label"] == "ready:needs-human"
    assert "existing dispatch lifecycle must finish before requeue" in plans["STXP-517"]["stop_conditions"]
    assert report["queue"] == []


def test_raw_linear_issue_nodes_do_not_bypass_safety_labels():
    report = dry_run_dispatch(
        projects=[
            {
                "id": "p1",
                "name": "HERMES",
                "summary": "Repo/carpeta local: /Users/dagago/.hermes/hermes-agent",
                "status": {"name": "In Progress", "type": "started"},
            }
        ],
        issues=[
            {
                "id": "uuid-1",
                "identifier": "STXP-509",
                "title": "Paused raw node",
                "description": "## Purpose\nBuild it.\n\n## Deliverables\n- Tests\n\n## Acceptance Criteria\n- Works",
                "state": {"name": "In Review", "type": "started"},
                "project": {"name": "HERMES"},
                "labels": {"nodes": [{"name": "automation-paused"}]},
                "updatedAt": "2026-05-21T00:00:00+00:00",
            },
            {
                "id": "uuid-2",
                "identifier": "STXP-510",
                "title": "Completed raw node",
                "description": "## Purpose\nBuild it.\n\n## Deliverables\n- Tests\n\n## Acceptance Criteria\n- Works",
                "state": {"name": "Done", "type": "completed"},
                "project": {"name": "HERMES"},
                "labels": {"nodes": []},
            },
        ],
    ).as_dict()
    plans = {item["issue_id"]: item for item in report["issues"]}

    assert plans["STXP-509"]["readiness_label"] == "ready:needs-human"
    assert "kill-switch label present" in plans["STXP-509"]["reasons"]
    assert plans["STXP-509"]["updated_at"] == "2026-05-21T00:00:00+00:00"
    assert plans["STXP-510"]["readiness_label"] == "ready:needs-human"
    assert "terminal issue state: Done" in plans["STXP-510"]["reasons"]
    assert report["queue"] == []


def test_plain_string_terminal_issue_statuses_are_not_dispatchable():
    issues = [
        {
            "id": "STXP-515",
            "title": "Already done string status",
            "description": "## Purpose\nBuild it.\n\n## Deliverables\n- Tests\n\n## Acceptance Criteria\n- Works",
            "status": "Done",
            "project": "HERMES",
            "labels": [],
        },
        {
            "id": "STXP-516",
            "title": "Canceled string status",
            "description": "## Purpose\nBuild it.\n\n## Deliverables\n- Tests\n\n## Acceptance Criteria\n- Works",
            "state": "Canceled",
            "project": "HERMES",
            "labels": [],
        },
        {
            "id": "STXP-517",
            "title": "Duplicate string status",
            "description": "## Purpose\nBuild it.\n\n## Deliverables\n- Tests\n\n## Acceptance Criteria\n- Works",
            "status": "Duplicate",
            "project": "HERMES",
            "labels": [],
        },
    ]

    report = dry_run_dispatch(
        projects=[
            {
                "id": "p1",
                "name": "HERMES",
                "summary": "Repo/carpeta local: /Users/dagago/.hermes/hermes-agent",
                "status": {"name": "In Progress", "type": "started"},
            }
        ],
        issues=issues,
    ).as_dict()
    plans = {item["issue_id"]: item for item in report["issues"]}

    assert report["queue"] == []
    assert all(plan["readiness_label"] == "ready:needs-human" for plan in plans.values())
    assert all("terminal issue state:" in " ".join(plan["reasons"]) for plan in plans.values())


def test_normalize_linear_connection_payload_accepts_nodes_connections():
    assert normalize_linear_connection_payload(
        {"issues": {"nodes": [{"identifier": "STXP-511"}, "ignored"]}},
        "issues",
    ) == [{"identifier": "STXP-511"}]
    assert normalize_linear_connection_payload(
        {"nodes": [{"identifier": "STXP-512"}]},
        "issues",
    ) == [{"identifier": "STXP-512"}]


def test_dispatch_priority_uses_due_date_demo_blocker_and_stale_review():
    projects = [
        {
            "id": "p1",
            "name": "HERMES",
            "summary": "Repo/carpeta local: /Users/dagago/.hermes/hermes-agent",
            "status": {"name": "In Progress", "type": "started"},
        }
    ]
    issues = [
        {
            "id": "STXP-610",
            "title": "Normal task",
            "description": "## Purpose\nBuild it.\n\n## Deliverables\n- Patch\n\n## Acceptance Criteria\n- Works",
            "status": {"name": "Todo", "type": "unstarted"},
            "priority": {"value": 3},
            "project": "HERMES",
            "labels": [],
        },
        {
            "id": "STXP-611",
            "title": "Demo blocker due today",
            "description": (
                "## Purpose\nUnblocks client demo today.\n\n"
                "## Deliverables\n- Patch\n\n"
                "## Acceptance Criteria\n- Works"
            ),
            "status": {"name": "Todo", "type": "unstarted"},
            "priority": {"value": 3},
            "dueDate": "2000-01-01",
            "project": "HERMES",
            "labels": [],
        },
        {
            "id": "STXP-612",
            "title": "Stale review",
            "description": "Worker evidence exists",
            "status": {"name": "In Review", "type": "started"},
            "priority": {"value": 3},
            "updatedAt": "2000-01-01T00:00:00Z",
            "project": "HERMES",
            "labels": [],
        },
    ]

    report = dry_run_dispatch(projects=projects, issues=issues).as_dict()

    assert [item["issue_id"] for item in report["queue"][:2]] == ["STXP-612", "STXP-611"]


def test_stxp_dry_run_cli_reads_snapshots(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))

    projects_path = tmp_path / "projects.json"
    issues_path = tmp_path / "issues.json"
    projects_path.write_text(
        json.dumps(
            {
                "projects": [
                    {
                        "id": "p1",
                        "name": "HERMES",
                        "summary": "Repo/carpeta local: /Users/dagago/.hermes/hermes-agent",
                        "status": {"name": "In Progress", "type": "started"},
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    issues_path.write_text(
        json.dumps(
            {
                "issues": [
                    {
                        "id": "STXP-600",
                        "title": "Implement CLI dry-run",
                        "description": (
                            "## Purpose\nBuild it.\n\n"
                            "## Deliverables\n- Command\n\n"
                            "## Acceptance Criteria\n- JSON report"
                        ),
                        "status": {"name": "Todo", "type": "unstarted"},
                        "priority": {"value": 2},
                        "project": "HERMES",
                        "labels": [],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    from hermes_cli import kanban as kanban_cli

    root = argparse.ArgumentParser()
    subparsers = root.add_subparsers(dest="command")
    kanban_cli.build_parser(subparsers)
    ns = root.parse_args(
        [
            "kanban",
            "stxp-dry-run",
            "--projects-json",
            str(projects_path),
            "--issues-json",
            str(issues_path),
            "--json",
        ]
    )

    assert kanban_cli.kanban_command(ns) == 0
    out = json.loads(capsys.readouterr().out)

    assert out["queue"][0]["issue_id"] == "STXP-600"
    assert out["queue"][0]["readiness_label"] == READINESS_AUTO


def test_linear_bootstrap_plan_detects_missing_primitives():
    snapshot = {
        "team": {
            "id": "team-1",
            "key": "STXP",
            "name": "SitioExpress",
            "states": {
                "nodes": [
                    {"name": "Backlog"},
                    {"name": "Todo"},
                    {"name": "In Progress"},
                    {"name": "In Review"},
                    {"name": "Done"},
                ]
            },
            "labels": {
                "nodes": [
                    {"name": "bot:linear-ops"},
                    {"name": "blocked"},
                    {"name": "blocked-on-human"},
                    {"name": "waiting-on-client"},
                ]
            },
        },
        "custom_views": [{"name": "Review Queue"}],
    }

    plan = stxp_linear_bootstrap.build_bootstrap_plan(snapshot)
    missing_label_names = {item["name"] for item in plan["missing"]["labels"]}
    missing_view_names = {item["name"] for item in plan["missing"]["custom_views"]}

    assert plan["team"]["id"] == "team-1"
    assert plan["missing"]["states"] == [stxp_linear_bootstrap.BLOCKED_STATE_PAYLOAD]
    assert "blocked-on-client" in missing_label_names
    assert "ready:auto-dispatch" in missing_label_names
    assert "Blocked" in missing_view_names
    assert "Agent Dispatch Queue" in missing_view_names
    assert "Review Queue" not in missing_view_names
    assert plan["counts"]["custom_views_manual"] >= 1


def test_linear_bootstrap_apply_builds_team_scoped_mutations(monkeypatch):
    plan = {
        "team": {"id": "team-1", "key": "STXP", "name": "SitioExpress"},
        "missing": {
            "labels": [
                {"name": "blocked-on-client", "description": "Client action required", "color": "#F2994A"}
            ],
            "states": [stxp_linear_bootstrap.BLOCKED_STATE_PAYLOAD],
            "custom_views": [
                {
                    "name": "Blocked",
                    "description": "Blocked work",
                    "color": "#EB5757",
                    "shared": True,
                    "filterData": {"state": {"name": {"eq": "Blocked"}}},
                }
            ],
        },
    }
    calls = []

    def fake_graphql(token, query, variables=None):
        calls.append((query, variables))
        if "issueLabelCreate" in query:
            return {"issueLabelCreate": {"success": True, "issueLabel": {"id": "label-1", **variables["input"]}}}
        if "workflowStateCreate" in query:
            return {"workflowStateCreate": {"success": True, "workflowState": {"id": "state-1", **variables["input"]}}}
        if "customViewCreate" in query:
            return {"customViewCreate": {"success": True, "customView": {"id": "view-1", **variables["input"]}}}
        raise AssertionError(query)

    monkeypatch.setattr(stxp_linear_bootstrap, "graphql", fake_graphql)

    created = stxp_linear_bootstrap.apply_bootstrap(
        "token",
        plan,
        apply_labels=True,
        apply_states=True,
        apply_views=True,
    )

    assert [item["name"] for item in created["labels"]] == ["blocked-on-client"]
    assert [item["name"] for item in created["states"]] == ["Blocked"]
    assert [item["name"] for item in created["custom_views"]] == ["Blocked"]
    assert all(call[1]["input"]["teamId"] == "team-1" for call in calls)


def test_linear_bootstrap_apply_rejects_failed_mutation(monkeypatch):
    plan = {
        "team": {"id": "team-1", "key": "STXP", "name": "SitioExpress"},
        "missing": {
            "labels": [{"name": "blocked-on-client", "description": "Client action required", "color": "#F2994A"}],
            "states": [],
            "custom_views": [],
        },
    }

    def fake_graphql(token, query, variables=None):
        if "issueLabelCreate" in query:
            return {"issueLabelCreate": {"success": False, "issueLabel": None}}
        raise AssertionError(query)

    monkeypatch.setattr(stxp_linear_bootstrap, "graphql", fake_graphql)

    with pytest.raises(RuntimeError, match="Linear label create failed"):
        stxp_linear_bootstrap.apply_bootstrap("token", plan, apply_labels=True)


def test_linear_bootstrap_main_records_post_apply_plan(monkeypatch, tmp_path, capsys):
    pre_snapshot = {
        "team": {
            "id": "team-1",
            "key": "STXP",
            "name": "SitioExpress",
            "states": {"nodes": [{"name": "Backlog"}, {"name": "Todo"}]},
            "labels": {"nodes": []},
        },
        "custom_views": [],
    }
    post_snapshot = {
        "team": {
            "id": "team-1",
            "key": "STXP",
            "name": "SitioExpress",
            "states": {
                "nodes": [{"name": name} for name in stxp_linear_bootstrap.stxp.REQUIRED_WORKFLOW_STATES]
            },
            "labels": {
                "nodes": [{"name": name} for name in stxp_linear_bootstrap.stxp.CURRENT_VERIFIED_CORE_LABELS]
            },
        },
        "custom_views": [{"name": name} for name in stxp_linear_bootstrap.BOOTSTRAPPABLE_VIEW_FILTERS],
    }
    snapshots = [pre_snapshot, post_snapshot]
    monkeypatch.setattr(stxp_linear_bootstrap, "linear_token", lambda: "token")
    monkeypatch.setattr(stxp_linear_bootstrap, "fetch_linear_bootstrap_snapshot", lambda token, team_key: snapshots.pop(0))
    monkeypatch.setattr(
        stxp_linear_bootstrap,
        "apply_bootstrap",
        lambda token, plan, **kwargs: {"labels": [{"name": "x"}], "states": [{"name": "Blocked"}], "custom_views": []},
    )

    assert stxp_linear_bootstrap.main(["--apply", "--out-dir", str(tmp_path), "--json"]) == 0
    out = json.loads(capsys.readouterr().out)

    assert out["pre_apply_plan"]["counts"]["labels_missing"] > 0
    assert out["plan"]["counts"]["labels_missing"] == 0
    assert out["plan"]["counts"]["states_missing"] == 0
    assert out["plan"]["counts"]["custom_views_missing"] == 0


def test_linear_bootstrap_plain_summary_uses_pre_apply_counts(monkeypatch, tmp_path, capsys):
    pre_snapshot = {
        "team": {
            "id": "team-1",
            "key": "STXP",
            "name": "SitioExpress",
            "states": {"nodes": [{"name": "Backlog"}, {"name": "Todo"}]},
            "labels": {"nodes": []},
        },
        "custom_views": [],
    }
    post_snapshot = {
        "team": {
            "id": "team-1",
            "key": "STXP",
            "name": "SitioExpress",
            "states": {"nodes": [{"name": name} for name in stxp_linear_bootstrap.stxp.REQUIRED_WORKFLOW_STATES]},
            "labels": {"nodes": [{"name": name} for name in stxp_linear_bootstrap.stxp.CURRENT_VERIFIED_CORE_LABELS]},
        },
        "custom_views": [{"name": name} for name in stxp_linear_bootstrap.BOOTSTRAPPABLE_VIEW_FILTERS],
    }
    snapshots = [pre_snapshot, post_snapshot]
    monkeypatch.setattr(stxp_linear_bootstrap, "linear_token", lambda: "token")
    monkeypatch.setattr(stxp_linear_bootstrap, "fetch_linear_bootstrap_snapshot", lambda token, team_key: snapshots.pop(0))
    monkeypatch.setattr(
        stxp_linear_bootstrap,
        "apply_bootstrap",
        lambda token, plan, **kwargs: {"labels": [{"name": "x"}], "states": [{"name": "Blocked"}], "custom_views": []},
    )

    assert stxp_linear_bootstrap.main(["--apply", "--out-dir", str(tmp_path)]) == 0
    first_line = capsys.readouterr().out.splitlines()[0]

    assert "missing before apply" in first_line
    assert "0 labels, 0 states, 0 views" not in first_line


def test_evidence_transition_plans_stop_workers_at_review_gate():
    start_plan = plan_dispatch_start("Todo")
    blocked_start = plan_dispatch_start("Blocked")
    end_plan = plan_dispatch_end("In Progress", "ready_for_review")

    assert start_plan.next_state == "In Progress"
    assert blocked_start.allowed is False
    assert blocked_start.next_state == "Blocked"
    assert end_plan.next_state == "In Review"
    assert "ready:review-only" in end_plan.labels_to_add
    assert end_plan.labels_to_remove == ("dispatch:queued", "dispatch:running", "dispatch:paused")
    assert "Done" not in {start_plan.next_state, end_plan.next_state}


def test_evidence_transition_blocks_or_falls_back_safely():
    blocked_plan = plan_dispatch_end("In Progress", "blocked", blocked_state_supported=True)
    fallback_plan = plan_dispatch_end("In Progress", "blocked", blocked_state_supported=False)
    failed_plan = plan_dispatch_end("In Progress", "failed")
    frozen_plan = plan_dispatch_end("In Progress", "ready_for_review", labels=["no-autotransition"])
    frozen_blocked_plan = plan_dispatch_end("In Progress", "needs_human_decision", labels=["no-autotransition"])
    frozen_failed_plan = plan_dispatch_end("In Progress", "failed", labels=["no-autotransition"])
    done_plan = plan_dispatch_end("Done", "ready_for_review")
    canceled_plan = plan_dispatch_end("Canceled", "blocked")
    duplicate_plan = plan_dispatch_end("Duplicate", "needs_human_decision")

    assert blocked_plan.next_state == "Blocked"
    assert "blocked" in blocked_plan.labels_to_add
    assert fallback_plan.next_state == "In Progress"
    assert "blocked-on-client" in fallback_plan.labels_to_add
    assert fallback_plan.labels_to_remove == ("dispatch:queued", "dispatch:running", "dispatch:paused")
    assert failed_plan.next_state == "In Progress"
    assert failed_plan.labels_to_add == ("dispatch:failed",)
    assert failed_plan.labels_to_remove == ("dispatch:queued", "dispatch:running", "dispatch:paused")
    assert frozen_plan.next_state == "In Progress"
    assert frozen_plan.labels_to_add == ("ready:review-only",)
    assert frozen_plan.labels_to_remove == ("dispatch:queued", "dispatch:running", "dispatch:paused")
    assert frozen_blocked_plan.next_state == "In Progress"
    assert frozen_blocked_plan.labels_to_add == ("blocked", "blocked-on-human")
    assert frozen_failed_plan.next_state == "In Progress"
    assert frozen_failed_plan.labels_to_add == ("dispatch:failed",)
    assert plan_dispatch_end("In Progress", "no_op").labels_to_remove == (
        "dispatch:queued",
        "dispatch:running",
        "dispatch:paused",
    )
    assert done_plan.allowed is False
    assert canceled_plan.allowed is False
    assert canceled_plan.next_state == "Canceled"
    assert duplicate_plan.allowed is False
    assert duplicate_plan.next_state == "Duplicate"


def test_evidence_no_autocomment_blocks_comment_writes():
    start_plan = plan_dispatch_start("Todo", labels=["no-autocomment"])
    end_plan = plan_dispatch_end("In Progress", "ready_for_review", labels=["no-autocomment"])

    assert start_plan.allowed is False
    assert start_plan.comment_required is False
    assert start_plan.next_state == "Todo"
    assert end_plan.allowed is False
    assert end_plan.comment_required is False
    assert end_plan.next_state == "In Progress"


def test_evidence_no_autotransition_does_not_override_forbidden_start_states():
    blocked_plan = plan_dispatch_start("Blocked", labels=["no-autotransition"])
    done_plan = plan_dispatch_start("Done", labels=["no-autotransition"])
    start_plan = plan_dispatch_start("Todo", labels=["no-autotransition"])

    assert blocked_plan.allowed is False
    assert blocked_plan.reason == "dispatch start from Blocked state is forbidden"
    assert done_plan.allowed is False
    assert done_plan.reason == "dispatch start from terminal state is forbidden"
    assert start_plan.allowed is True
    assert start_plan.next_state == "Todo"


def test_evidence_comment_renderers_are_idempotent_and_complete():
    evidence = DispatchRunEvidence(
        issue_id="STXP-700",
        runner="stxp-codex-builder",
        role_label="bot:codex-builder",
        result="ready_for_review",
        reason="AC and DoD are clear",
        branch_worktree="STXP-700-demo /tmp/worktree",
        files_changed=("hermes_cli/example.py",),
        commands_tests=("pytest tests/example.py - passed",),
        artifacts=("screenshot://desktop",),
        stop_conditions=("dirty user work", "failing tests"),
    )
    start = render_dispatch_start(evidence, plan_dispatch_start("Todo"))
    end = render_dispatch_end(evidence, plan_dispatch_end("In Progress", "ready_for_review"))
    handoff = render_developer_handoff(
        issue_id="STXP-700",
        changed=("hermes_cli/example.py",),
        checks=("pytest tests/example.py - passed",),
        verification=("manual smoke",),
    )

    assert "<!-- linear-ops:dispatch:start:STXP-700:bot:codex-builder -->" in start
    assert "<!-- linear-ops:dispatch:end:STXP-700:bot:codex-builder -->" in end
    assert "Run result: ready_for_review" in end
    assert "Reason: AC and DoD are clear" in end
    assert "Labels to remove: dispatch:queued, dispatch:running, dispatch:paused" in end
    assert "Next state: In Review" in end
    assert "<!-- linear-review:evidence:STXP-700 -->" in handoff


def test_blocker_comment_names_owner_and_next_action():
    evidence = DispatchRunEvidence(
        issue_id="STXP-701",
        runner="stxp-linear-ops",
        role_label="bot:linear-ops",
        result="needs_human_decision",
        blocker_owner="Diego",
        blocker_reason="needs production approval",
        blocker_next_action="approve deployment window",
    )
    plan = plan_dispatch_end("In Progress", "needs_human_decision")

    body = render_blocker(evidence, plan)

    assert "<!-- linear-ops:blocker:STXP-701 -->" in body
    assert "- Owner: Diego" in body
    assert "- Next action: approve deployment window" in body


def test_stxp_evidence_plan_cli_renders_json(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))

    from hermes_cli import kanban as kanban_cli

    root = argparse.ArgumentParser()
    subparsers = root.add_subparsers(dest="command")
    kanban_cli.build_parser(subparsers)
    ns = root.parse_args(
        [
            "kanban",
            "stxp-evidence-plan",
            "--issue-id",
            "STXP-702",
            "--current-state",
            "In Progress",
            "--result",
            "ready_for_review",
            "--changed",
            "hermes_cli/stxp_evidence.py",
            "--check",
            "pytest - passed",
            "--json",
        ]
    )

    assert kanban_cli.kanban_command(ns) == 0
    out = json.loads(capsys.readouterr().out)

    assert out["plan"]["next_state"] == "In Review"
    assert "<!-- linear-ops:dispatch:end:STXP-702:bot:codex-builder -->" in out["comment"]
    assert "<!-- linear-review:evidence:STXP-702 -->" in out["developer_handoff"]


def test_stxp_evidence_plan_cli_honors_no_autocomment(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))

    from hermes_cli import kanban as kanban_cli

    root = argparse.ArgumentParser()
    subparsers = root.add_subparsers(dest="command")
    kanban_cli.build_parser(subparsers)
    ns = root.parse_args(
        [
            "kanban",
            "stxp-evidence-plan",
            "--issue-id",
            "STXP-705",
            "--current-state",
            "In Progress",
            "--result",
            "ready_for_review",
            "--label",
            "no-autocomment",
            "--json",
        ]
    )

    assert kanban_cli.kanban_command(ns) == 0
    out = json.loads(capsys.readouterr().out)

    assert out["plan"]["allowed"] is False
    assert out["plan"]["comment_required"] is False
    assert out["comment"] is None
    assert "developer_handoff" not in out


def test_stxp_evidence_plan_plain_text_suppresses_none_comment(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))

    from hermes_cli import kanban as kanban_cli

    root = argparse.ArgumentParser()
    subparsers = root.add_subparsers(dest="command")
    kanban_cli.build_parser(subparsers)
    ns = root.parse_args(
        [
            "kanban",
            "stxp-evidence-plan",
            "--issue-id",
            "STXP-705",
            "--current-state",
            "In Progress",
            "--result",
            "ready_for_review",
            "--label",
            "no-autocomment",
        ]
    )

    assert kanban_cli.kanban_command(ns) == 0
    captured = capsys.readouterr()

    assert captured.out == ""


def test_stxp_evidence_plan_plain_text_includes_review_handoff_marker(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))

    from hermes_cli import kanban as kanban_cli

    root = argparse.ArgumentParser()
    subparsers = root.add_subparsers(dest="command")
    kanban_cli.build_parser(subparsers)
    ns = root.parse_args(
        [
            "kanban",
            "stxp-evidence-plan",
            "--issue-id",
            "STXP-708",
            "--current-state",
            "In Progress",
            "--result",
            "ready_for_review",
            "--changed",
            "hermes_cli/stxp_evidence.py",
            "--check",
            "pytest - passed",
        ]
    )

    assert kanban_cli.kanban_command(ns) == 0
    out = capsys.readouterr().out

    assert "<!-- linear-ops:dispatch:end:STXP-708:bot:codex-builder -->" in out
    assert "<!-- linear-review:evidence:STXP-708 -->" in out


def test_stxp_evidence_plan_cli_only_handoffs_allowed_end_events(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))

    from hermes_cli import kanban as kanban_cli

    root = argparse.ArgumentParser()
    subparsers = root.add_subparsers(dest="command")
    kanban_cli.build_parser(subparsers)
    start_ns = root.parse_args(
        [
            "kanban",
            "stxp-evidence-plan",
            "--issue-id",
            "STXP-706",
            "--event",
            "start",
            "--current-state",
            "Todo",
            "--json",
        ]
    )
    done_ns = root.parse_args(
        [
            "kanban",
            "stxp-evidence-plan",
            "--issue-id",
            "STXP-707",
            "--current-state",
            "Done",
            "--result",
            "ready_for_review",
            "--json",
        ]
    )

    assert kanban_cli.kanban_command(start_ns) == 0
    start_out = json.loads(capsys.readouterr().out)
    assert start_out["comment"] is not None
    assert "developer_handoff" not in start_out

    assert kanban_cli.kanban_command(done_ns) == 0
    done_out = json.loads(capsys.readouterr().out)
    assert done_out["plan"]["allowed"] is False
    assert done_out["comment"] is None
    assert "developer_handoff" not in done_out


def test_upsert_issue_comment_updates_existing_marker(monkeypatch):
    calls = []
    marker_text = "<!-- linear-ops:dispatch:end:STXP-703:bot:codex-builder -->"

    def fake_graphql(token, query, variables=None):
        calls.append((query, variables))
        if "comments(first: 50" in query:
            return {
                "issue": {
                    "id": "issue-1",
                    "comments": {
                        "nodes": [{"id": "comment-1", "body": f"{marker_text}\nold"}],
                        "pageInfo": {"hasNextPage": False, "endCursor": None},
                    },
                }
            }
        if "commentUpdate" in query:
            return {
                "commentUpdate": {
                    "success": True,
                    "comment": {"id": variables["id"], "body": variables["input"]["body"]},
                }
            }
        raise AssertionError(query)

    monkeypatch.setattr("hermes_cli.stxp_evidence.graphql", fake_graphql)

    result = upsert_issue_comment("token", "STXP-703", marker_text, f"{marker_text}\nnew")

    assert result["action"] == "updated"
    assert result["comment"]["body"].endswith("new")
    assert any("commentUpdate" in call[0] for call in calls)


def test_upsert_issue_comment_creates_when_marker_missing(monkeypatch):
    marker_text = "<!-- linear-ops:dispatch:start:STXP-704:bot:codex-builder -->"

    def fake_graphql(token, query, variables=None):
        if "comments(first: 50" in query:
            return {
                "issue": {
                    "id": "issue-2",
                    "comments": {
                        "nodes": [],
                        "pageInfo": {"hasNextPage": False, "endCursor": None},
                    },
                }
            }
        if "commentCreate" in query:
            return {
                "commentCreate": {
                    "success": True,
                    "comment": {
                        "id": "comment-2",
                        "body": variables["input"]["body"],
                        "issueId": variables["input"]["issueId"],
                    }
                }
            }
        raise AssertionError(query)

    monkeypatch.setattr("hermes_cli.stxp_evidence.graphql", fake_graphql)

    result = upsert_issue_comment("token", "STXP-704", marker_text, f"{marker_text}\nnew")

    assert result["action"] == "created"
    assert result["comment"]["issueId"] == "issue-2"


def test_upsert_issue_comment_rejects_failed_linear_mutation(monkeypatch):
    marker_text = "<!-- linear-ops:dispatch:start:STXP-704:bot:codex-builder -->"

    def fake_graphql(token, query, variables=None):
        if "comments(first: 50" in query:
            return {
                "issue": {
                    "id": "issue-2",
                    "comments": {"nodes": [], "pageInfo": {"hasNextPage": False, "endCursor": None}},
                }
            }
        if "commentCreate" in query:
            return {"commentCreate": {"success": False, "comment": None}}
        raise AssertionError(query)

    monkeypatch.setattr("hermes_cli.stxp_evidence.graphql", fake_graphql)

    with pytest.raises(RuntimeError, match="Linear comment create failed"):
        upsert_issue_comment("token", "STXP-704", marker_text, f"{marker_text}\nnew")


def test_review_gate_allows_done_only_with_independent_approval():
    plan = plan_review_gate(
        issue_id="STXP-800",
        implementer="stxp-codex-builder",
        reviewer="stxp-reviewer",
        decision="approve",
        comments=[evidence_marker("STXP-800")],
        independent_verification=True,
    )

    assert plan.done_allowed is True
    assert plan.next_state == "Done"
    assert "review:approved-by-agent" in plan.labels_to_add
    body = render_review_approval(plan, reviewer="stxp-reviewer", scorecard=("AC1: pass + tests",))
    assert "<!-- linear-review:approved:STXP-800 -->" in body
    assert "Decision: move to Done." in body


def test_review_gate_rejects_non_reviewer_done_approval():
    plan = plan_review_gate(
        issue_id="STXP-804",
        implementer="stxp-codex-builder",
        reviewer="stxp-product-builder",
        decision="approve",
        comments=[evidence_marker("STXP-804")],
        independent_verification=True,
    )

    assert plan.done_allowed is False
    assert plan.next_state == "In Review"
    assert "reviewer is not authorized to approve Done" in plan.reasons
    assert "review:changes-requested" in plan.labels_to_add


def test_review_gate_rejects_browser_qa_done_approval():
    plan = plan_review_gate(
        issue_id="STXP-806",
        implementer="stxp-codex-builder",
        reviewer="stxp-browser-qa",
        decision="approve",
        comments=[evidence_marker("STXP-806")],
        independent_verification=True,
    )

    assert plan.done_allowed is False
    assert plan.next_state == "In Review"
    assert "reviewer is not authorized to approve Done" in plan.reasons


def test_review_gate_allows_explicit_human_reviewer_with_approval():
    plan = plan_review_gate(
        issue_id="STXP-805",
        implementer="stxp-codex-builder",
        reviewer="diego",
        decision="approve",
        comments=[evidence_marker("STXP-805")],
        independent_verification=True,
        human_approved=True,
    )

    assert plan.done_allowed is True
    assert plan.next_state == "Done"


def test_review_gate_blocks_self_review_and_missing_evidence():
    plan = plan_review_gate(
        issue_id="STXP-801",
        implementer="stxp-codex-builder",
        reviewer="stxp-codex-builder",
        decision="approve",
        comments=[],
        independent_verification=False,
    )

    assert plan.done_allowed is False
    assert plan.next_state == "In Review"
    assert "same actor cannot implement and approve" in plan.reasons
    assert "developer evidence marker missing" in plan.reasons
    body = render_review_rejection(plan, reviewer="stxp-codex-builder", blocking_items=())
    assert "<!-- linear-review:rejected:STXP-801 -->" in body


def test_review_gate_escalates_credentialed_risk_to_human():
    plan = plan_review_gate(
        issue_id="STXP-802",
        implementer="stxp-codex-builder",
        reviewer="stxp-reviewer",
        decision="approve",
        risk_labels=["risk:credentialed-action", "risk:client-facing"],
        comments=[evidence_marker("STXP-802")],
        independent_verification=True,
        risk_acknowledged=True,
    )

    assert risk_class_from_labels(["risk:client-facing"]) == "client-facing"
    assert plan.risk_class == "credentialed-action"
    assert plan.done_allowed is False
    assert plan.human_required is True
    assert plan.next_state == "Blocked"
    assert "review:human-required" in plan.labels_to_add


def test_review_gate_marks_explicit_human_required_decision():
    plan = plan_review_gate(
        issue_id="STXP-803",
        implementer="stxp-codex-builder",
        reviewer="stxp-reviewer",
        decision="human_required",
        comments=[evidence_marker("STXP-803")],
        independent_verification=True,
    )

    assert plan.done_allowed is False
    assert plan.human_required is True
    assert plan.next_state == "Blocked"
    assert "review:human-required" in plan.labels_to_add


def test_review_queue_scanner_orders_review_only_items():
    queue = scan_review_queue(
        {
            "issues": [
                {
                    "issue_id": "STXP-850",
                    "title": "Low",
                    "readiness_label": "ready:review-only",
                    "priority_score": 10,
                    "risk_labels": [],
                },
                {
                    "issue_id": "STXP-849",
                    "title": "High",
                    "readiness_label": "ready:review-only",
                    "priority_score": 100,
                    "risk_labels": ["risk:production"],
                },
                {
                    "issue_id": "STXP-848",
                    "title": "Not review",
                    "readiness_label": "ready:auto-dispatch",
                    "priority_score": 999,
                },
            ]
        }
    )

    assert [item["issue_id"] for item in queue] == ["STXP-849", "STXP-850"]
    assert queue[0]["runner_profile"] == "stxp-reviewer"


def test_stxp_review_plan_cli_renders_json(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))

    from hermes_cli import kanban as kanban_cli

    root = argparse.ArgumentParser()
    subparsers = root.add_subparsers(dest="command")
    kanban_cli.build_parser(subparsers)
    ns = root.parse_args(
        [
            "kanban",
            "stxp-review-plan",
            "--issue-id",
            "STXP-803",
            "--implementer",
            "stxp-codex-builder",
            "--reviewer",
            "stxp-reviewer",
            "--decision",
            "approve",
            "--evidence-found",
            "--independent-verification",
            "--json",
        ]
    )

    assert kanban_cli.kanban_command(ns) == 0
    out = json.loads(capsys.readouterr().out)

    assert out["plan"]["done_allowed"] is True
    assert "<!-- linear-review:approved:STXP-803 -->" in out["comment"]


def test_stxp_review_scan_cli_reads_report(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    report_path = tmp_path / "report.json"
    report_path.write_text(
        json.dumps(
            {
                "issues": [
                    {
                        "issue_id": "STXP-812",
                        "title": "Ready for review",
                        "readiness_label": "ready:review-only",
                        "priority_score": 30,
                    },
                    {
                        "issue_id": "STXP-813",
                        "title": "Not review",
                        "readiness_label": "ready:auto-dispatch",
                        "priority_score": 100,
                    },
                ]
            }
        ),
        encoding="utf-8",
    )

    from hermes_cli import kanban as kanban_cli

    root = argparse.ArgumentParser()
    subparsers = root.add_subparsers(dest="command")
    kanban_cli.build_parser(subparsers)
    ns = root.parse_args(
        [
            "kanban",
            "stxp-review-scan",
            "--report-json",
            str(report_path),
            "--json",
        ]
    )

    assert kanban_cli.kanban_command(ns) == 0
    out = json.loads(capsys.readouterr().out)

    assert out["review_queue_total"] == 1
    assert out["review_queue"][0]["issue_id"] == "STXP-812"


def test_slack_digest_waits_for_linear_evidence_and_builds_sections():
    report = {
        "projects": [{"name": "HERMES"}],
        "issues": [
            {
                "issue_id": "STXP-900",
                "title": "Needs Diego",
                "project": "HERMES",
                "readiness_label": "ready:needs-human",
                "updatedAt": "2026-05-21T00:00:00+00:00",
            },
            {
                "issue_id": "STXP-901",
                "title": "Review item",
                "project": "HERMES",
                "readiness_label": "ready:review-only",
                "updatedAt": "2026-05-20T00:00:00+00:00",
            },
        ],
        "queue": [
            {
                "issue_id": "STXP-901",
                "title": "Review item",
                "project": "HERMES",
                "readiness_label": "ready:review-only",
                "runner_profile": "stxp-reviewer",
            }
        ],
        "refused": [
            {
                "issue_id": "STXP-900",
                "title": "Needs Diego",
                "project": "HERMES",
                "readiness_label": "ready:needs-human",
                "runner_profile": None,
                "reasons": ["human input required"],
            }
        ],
    }

    blocked = plan_slack_digest(report, linear_evidence_committed=False)
    allowed = plan_slack_digest(report, linear_evidence_committed=True)

    assert blocked.delivery_allowed is False
    assert "Linear evidence" in blocked.reason
    assert allowed.delivery_allowed is True
    assert allowed.summary["queued"] == 1
    assert allowed.summary["channel_routes"] == 1
    assert allowed.summary["channel_routes_missing"] == 1
    assert allowed.sections["needs_diego"][0].startswith("STXP-900")
    assert allowed.sections["review"][0].startswith("STXP-901")
    payload = render_slack_payload(allowed)
    assert payload["text"].startswith("STXP digest:")
    assert any("needs_diego" in block["text"]["text"] for block in payload["blocks"])
    assert any("channel_routing" in block["text"]["text"] for block in payload["blocks"])


def test_project_channel_routes_use_configured_channels_and_recommend_missing_ones():
    report = {
        "projects": [
            {"name": "HERMES", "policy": "enabled", "slack_channel": "#stxp-hermes"},
            {"name": "Pet n GO", "policy": "enabled", "slack_channel": None},
        ],
        "issues": [
            {"issue_id": "STXP-920", "project": "HERMES", "readiness_label": "ready:review-only"},
            {"issue_id": "STXP-921", "project": "Pet n GO", "readiness_label": "ready:auto-dispatch"},
        ],
        "queue": [{"issue_id": "STXP-921", "project": "Pet n GO"}],
        "refused": [{"issue_id": "STXP-922", "project": "Pet n GO"}],
    }

    routes = plan_project_channel_routes(report, default_channel="#global")
    by_project = {route["project"]: route for route in routes}

    assert recommended_project_channel("Fer Cantú — Demo IA") == "#stxp-fer-cantu-demo-ia"
    assert by_project["HERMES"]["target_channel"] == "#stxp-hermes"
    assert by_project["HERMES"]["configured"] is True
    assert by_project["Pet n GO"]["target_channel"] == "#global"
    assert by_project["Pet n GO"]["recommended_channel"] == "#stxp-pet-n-go"
    assert by_project["Pet n GO"]["configured"] is False
    assert by_project["Pet n GO"]["queued"] == 1
    assert by_project["Pet n GO"]["refused"] == 1


def test_project_channel_routes_ignore_invalid_numeric_hashtags():
    report = {
        "projects": [{"name": "SitioExpress Site", "policy": "enabled", "slack_channel": "#20"}],
        "issues": [],
        "queue": [],
        "refused": [],
    }

    route = plan_project_channel_routes(report, default_channel="#global")[0]

    assert route["configured"] is False
    assert route["configured_channel"] is None
    assert route["target_channel"] == "#global"
    assert route["recommended_channel"] == "#stxp-sitioexpress-site"


def test_slack_delivery_falls_back_to_linear_when_blocked_or_unconfigured():
    report = {"projects": [], "issues": [], "queue": [], "refused": []}
    blocked_plan = plan_slack_digest(report, linear_evidence_committed=False)
    allowed_plan = plan_slack_digest(report, linear_evidence_committed=True)

    blocked = deliver_slack_digest(blocked_plan)
    missing_webhook = deliver_slack_digest(allowed_plan)

    assert blocked.attempted is False
    assert blocked.fallback_to_linear is True
    assert missing_webhook.delivered is False
    assert missing_webhook.reason == "missing Slack webhook; keep Linear-only evidence"


def test_slack_delivery_invalid_webhook_falls_back_to_linear():
    plan = plan_slack_digest({"projects": [], "issues": [], "queue": [], "refused": []}, linear_evidence_committed=True)

    result = deliver_slack_digest(plan, webhook_url="not-a-url")

    assert result.attempted is True
    assert result.delivered is False
    assert result.fallback_to_linear is True
    assert "Slack delivery failed" in result.reason


def test_slack_payload_escapes_linear_text_mentions():
    report = {
        "projects": [{"name": "HERMES <ops>", "slack_channel": "#stxp-hermes"}],
        "issues": [
            {
                "issue_id": "STXP-912",
                "title": "Do not ping <!channel> or <@U12345678>",
                "project": "HERMES <ops>",
                "readiness_label": "ready:review-only",
                "priority_score": 10,
            }
        ],
        "queue": [
            {
                "issue_id": "STXP-912",
                "title": "Do not ping <!channel> or <@U12345678>",
                "project": "HERMES <ops>",
                "readiness_label": "ready:review-only",
                "runner_profile": "stxp-reviewer",
                "priority_score": 10,
            }
        ],
        "refused": [],
    }
    payload = render_slack_payload(plan_slack_digest(report, linear_evidence_committed=True))
    serialized = json.dumps(payload)

    assert "<!channel>" not in serialized
    assert "<@U12345678>" not in serialized
    assert "&lt;!channel&gt;" in serialized
    assert "HERMES &lt;ops&gt;" in serialized


def test_scheduler_tick_scans_review_queue_and_falls_back_to_linear():
    report = {
        "projects": [],
        "issues": [
            {
                "issue_id": "STXP-912",
                "title": "Review me",
                "readiness_label": "ready:review-only",
                "priority_score": 10,
            }
        ],
        "queue": [],
        "refused": [],
    }

    tick = run_scheduler_tick(report, linear_evidence_committed=True)

    assert "review_queue_scanned" in tick.actions
    assert "linear_only_fallback" in tick.actions
    assert tick.review_queue[0]["issue_id"] == "STXP-912"
    assert tick.delivery["reason"] == "missing Slack webhook; keep Linear-only evidence"
    assert tick.digest["summary"]["channel_routes"] == 1


def test_stxp_scheduler_tick_cli_reads_report(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    report_path = tmp_path / "report.json"
    report_path.write_text(
        json.dumps(
            {
                "projects": [],
                "issues": [
                    {
                        "issue_id": "STXP-914",
                        "title": "Review me",
                        "readiness_label": "ready:review-only",
                        "priority_score": 10,
                    }
                ],
                "queue": [],
                "refused": [],
            }
        ),
        encoding="utf-8",
    )

    from hermes_cli import kanban as kanban_cli

    root = argparse.ArgumentParser()
    subparsers = root.add_subparsers(dest="command")
    kanban_cli.build_parser(subparsers)
    ns = root.parse_args(
        [
            "kanban",
            "stxp-scheduler-tick",
            "--report-json",
            str(report_path),
            "--linear-evidence-committed",
            "--json",
        ]
    )

    assert kanban_cli.kanban_command(ns) == 0
    out = json.loads(capsys.readouterr().out)

    assert "review_queue_scanned" in out["actions"]
    assert "linear_only_fallback" in out["actions"]
    assert out["review_queue"][0]["issue_id"] == "STXP-914"


def test_stxp_scheduler_tick_module_entrypoint_reads_report(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    report_path = tmp_path / "report.json"
    report_path.write_text(
        json.dumps(
            {
                "projects": [],
                "issues": [
                    {
                        "issue_id": "STXP-915",
                        "title": "Review me",
                        "readiness_label": "ready:review-only",
                        "priority_score": 10,
                    }
                ],
                "queue": [],
                "refused": [],
            }
        ),
        encoding="utf-8",
    )

    from hermes_cli import stxp_scheduler_tick

    assert stxp_scheduler_tick.main(["--report-json", str(report_path), "--linear-evidence-committed", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)

    assert "review_queue_scanned" in out["tick"]["actions"]
    assert out["tick"]["review_queue"][0]["issue_id"] == "STXP-915"


def test_stxp_scheduler_tick_module_uses_active_home_defaults(monkeypatch, tmp_path, capsys):
    home = tmp_path / "home"
    monkeypatch.setenv("HERMES_HOME", str(home))
    reports_dir = home / "stxp-execution-os" / "snapshots"
    reports_dir.mkdir(parents=True)
    report_path = reports_dir / "stxp-dispatch-dry-run-20260523T000000Z.json"
    report_path.write_text(json.dumps({"projects": [], "issues": [], "queue": [], "refused": []}), encoding="utf-8")

    from hermes_cli import stxp_scheduler_tick

    assert stxp_scheduler_tick.main(["--latest-report", "--linear-evidence-committed", "--write-receipt", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)

    assert out["report_path"] == str(report_path)
    assert out["receipt_path"].startswith(str(home / "stxp-execution-os" / "scheduler"))


def test_stxp_scheduler_tick_loads_dotenv_for_slack_delivery(monkeypatch, tmp_path, capsys):
    home = tmp_path / "home"
    monkeypatch.setenv("HERMES_HOME", str(home))
    home.mkdir()
    (home / ".env").write_text("STXP_SLACK_WEBHOOK_URL=https://hooks.slack.test/T/1\n", encoding="utf-8")
    report_path = tmp_path / "report.json"
    report_path.write_text(json.dumps({"projects": [], "issues": [], "queue": [], "refused": []}), encoding="utf-8")

    from hermes_cli import stxp_scheduler_tick

    observed: dict[str, str | None] = {}

    def fake_tick(report, *, channel, channel_prefix, linear_evidence_committed, webhook_url):
        observed["webhook_url"] = webhook_url

        class FakeTick:
            actions = ("slack_digest_planned",)
            review_queue = []
            delivery = {"reason": "fake"}

            def as_dict(self):
                return {
                    "actions": list(self.actions),
                    "review_queue": [],
                    "delivery": self.delivery,
                    "digest": {},
                    "policy": {},
                }

        return FakeTick()

    monkeypatch.setattr(stxp_scheduler_tick, "run_scheduler_tick", fake_tick)

    assert stxp_scheduler_tick.main(["--report-json", str(report_path), "--linear-evidence-committed", "--deliver-slack", "--json"]) == 0
    capsys.readouterr()

    assert observed["webhook_url"] == "https://hooks.slack.test/T/1"


def test_stxp_slack_webhook_env_is_registered_for_setup():
    from hermes_cli.config import OPTIONAL_ENV_VARS

    entry = OPTIONAL_ENV_VARS["STXP_SLACK_WEBHOOK_URL"]

    assert entry["category"] == "messaging"
    assert entry["password"] is True


def test_stxp_scheduler_tick_commits_linear_evidence_before_slack(monkeypatch, tmp_path, capsys):
    home = tmp_path / "home"
    monkeypatch.setenv("HERMES_HOME", str(home))
    home.mkdir()
    (home / ".env").write_text("STXP_SLACK_WEBHOOK_URL=https://hooks.slack.test/T/1\n", encoding="utf-8")
    report_path = tmp_path / "stxp-dispatch-dry-run-20260523T000000Z.json"
    report_path.write_text(json.dumps({"projects": [], "issues": [], "queue": [], "refused": []}), encoding="utf-8")

    from hermes_cli import stxp_scheduler_tick

    observed: dict[str, object] = {}
    monkeypatch.setattr(stxp_scheduler_tick, "linear_token", lambda: "linear-token")
    monkeypatch.setattr(
        stxp_scheduler_tick,
        "upsert_issue_comment",
        lambda token, issue_id, marker, body: observed.update(
            {
                "token": token,
                "issue_id": issue_id,
                "marker": marker,
                "body": body,
            }
        )
        or {"action": "created", "comment": {"id": "comment-1"}},
    )

    def fake_tick(report, *, channel, channel_prefix, linear_evidence_committed, webhook_url):
        observed["linear_evidence_committed"] = linear_evidence_committed
        observed["webhook_url"] = webhook_url

        class FakeTick:
            actions = ("slack_digest_planned", "slack_digest_delivered")
            review_queue = []
            delivery = {"reason": "fake"}

            def as_dict(self):
                return {
                    "actions": list(self.actions),
                    "review_queue": [],
                    "delivery": self.delivery,
                    "digest": {},
                    "policy": {},
                }

        return FakeTick()

    monkeypatch.setattr(stxp_scheduler_tick, "run_scheduler_tick", fake_tick)

    assert (
        stxp_scheduler_tick.main(
            [
                "--report-json",
                str(report_path),
                "--commit-linear-evidence",
                "--linear-evidence-issue",
                "STXP-304",
                "--deliver-slack",
                "--json",
            ]
        )
        == 0
    )
    out = json.loads(capsys.readouterr().out)

    assert observed["issue_id"] == "STXP-304"
    assert "linear-ops:scheduler-evidence:stxp-dispatch-dry-run-20260523T000000Z" in observed["marker"]
    assert observed["linear_evidence_committed"] is True
    assert observed["webhook_url"] == "https://hooks.slack.test/T/1"
    assert out["linear_evidence_write"]["action"] == "created"


def test_stxp_linear_snapshot_module_uses_active_home_default_out_dir(monkeypatch, tmp_path, capsys):
    home = tmp_path / "home"
    monkeypatch.setenv("HERMES_HOME", str(home))

    from hermes_cli import stxp_linear_snapshot

    monkeypatch.setattr(stxp_linear_snapshot, "_linear_token", lambda: "token")
    monkeypatch.setattr(
        stxp_linear_snapshot,
        "_fetch_team",
        lambda token, key: {"id": "team-1", "key": key, "name": "SitioExpress"},
    )

    def fake_fetch_connection(token, query, team_id, key):
        if key == "projects":
            return [
                {
                    "id": "p1",
                    "name": "HERMES",
                    "description": "Repo/carpeta local: /Users/dagago/.hermes/hermes-agent",
                    "content": "",
                    "status": {"name": "In Progress", "type": "started"},
                    "initiatives": {"nodes": []},
                }
            ]
        return [
            {
                "id": "uuid-1",
                "identifier": "STXP-916",
                "title": "Snapshot me",
                "description": "## Purpose\nBuild it.\n\n## Deliverables\n- Tests\n\n## Acceptance Criteria\n- Works",
                "state": {"name": "Todo", "type": "unstarted"},
                "priority": 2,
                "project": {"name": "HERMES"},
                "labels": {"nodes": []},
            },
            {
                "id": "uuid-2",
                "identifier": "STXP-917",
                "title": "Already closed",
                "description": "## Purpose\nClosed.\n\n## Deliverables\n- None\n\n## Acceptance Criteria\n- Closed",
                "state": {"name": "Done", "type": "completed"},
                "priority": 2,
                "project": {"name": "HERMES"},
                "labels": {"nodes": []},
            }
        ]

    monkeypatch.setattr(stxp_linear_snapshot, "_fetch_connection", fake_fetch_connection)

    assert stxp_linear_snapshot.main(["--json"]) == 0
    out = json.loads(capsys.readouterr().out)

    assert out["snapshot_path"].startswith(str(home / "stxp-execution-os" / "snapshots"))
    assert out["report_path"].startswith(str(home / "stxp-execution-os" / "snapshots"))
    assert out["issues"] == 1
    assert out["terminal_issues_skipped"] == 1
    assert out["queue"] == 1
    report = json.loads(Path(out["report_path"]).read_text(encoding="utf-8"))
    snapshot = json.loads(Path(out["snapshot_path"]).read_text(encoding="utf-8"))
    assert [issue["issue_id"] for issue in report["issues"]] == ["STXP-916"]
    assert [issue["id"] for issue in snapshot["terminal_issues_skipped"]] == ["STXP-917"]


def test_escalations_cover_blocked_and_review_aging():
    now = datetime(2026, 5, 23, tzinfo=timezone.utc)
    escalations = build_escalations(
        [
            {
                "issue_id": "STXP-910",
                "readiness_label": "ready:needs-project-map",
                "updatedAt": "2026-05-21T00:00:00+00:00",
            },
            {
                "issue_id": "STXP-911",
                "readiness_label": "ready:review-only",
                "updatedAt": "2026-05-20T00:00:00+00:00",
            },
        ],
        now=now,
    )

    assert "STXP-910: blocked/needs Diego for 48h" in escalations
    assert "STXP-911: review waiting 72h" in escalations


def test_stxp_digest_plan_cli_reads_report(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    report_path = tmp_path / "report.json"
    report_path.write_text(
        json.dumps(
            {
                "projects": [],
                "issues": [],
                "queue": [],
                "refused": [],
            }
        ),
        encoding="utf-8",
    )

    from hermes_cli import kanban as kanban_cli

    root = argparse.ArgumentParser()
    subparsers = root.add_subparsers(dest="command")
    kanban_cli.build_parser(subparsers)
    ns = root.parse_args(
        [
            "kanban",
            "stxp-digest-plan",
            "--report-json",
            str(report_path),
            "--linear-evidence-committed",
            "--json",
        ]
    )

    assert kanban_cli.kanban_command(ns) == 0
    out = json.loads(capsys.readouterr().out)

    assert out["delivery_allowed"] is True
    assert out["channel"] == "#sitioexpress-agent-ops"


def test_autonomy_metrics_and_rollout_plan_are_value_oriented():
    report = {
        "projects": [
            {"name": "HERMES", "policy": "enabled"},
            {"name": "Fer Cantú", "policy": "needs-project-map"},
        ],
        "issues": [
            {
                "issue_id": "STXP-920",
                "readiness_label": "ready:auto-dispatch",
                "risk_labels": ["risk:production"],
            },
            {
                "issue_id": "STXP-921",
                "readiness_label": "ready:needs-human",
                "risk_labels": [],
            },
            {
                "issue_id": "STXP-922",
                "readiness_label": "ready:review-only",
                "risk_labels": ["risk:client-facing"],
            },
        ],
        "queue": [{"issue_id": "STXP-920"}],
        "refused": [{"issue_id": "STXP-921"}],
    }

    metrics = compute_autonomy_metrics(report)
    rollout = plan_rollout(report, global_dispatch_enabled=False)

    assert metrics.projects_total == 2
    assert metrics.queue_total == 1
    assert metrics.needs_diego_total == 1
    assert metrics.review_queue_total == 1
    assert metrics.risk_counts["risk:production"] == 1
    assert rollout.phase == "controlled-pilot"
    assert "some projects still need repo/runtime mapping" in rollout.reasons
    assert "HERMES" in rollout.enabled_projects


def test_stxp_metrics_plan_cli_reads_report(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    report_path = tmp_path / "report.json"
    report_path.write_text(
        json.dumps(
            {
                "projects": [{"name": "HERMES", "policy": "enabled"}],
                "issues": [],
                "queue": [],
                "refused": [],
            }
        ),
        encoding="utf-8",
    )

    from hermes_cli import kanban as kanban_cli

    root = argparse.ArgumentParser()
    subparsers = root.add_subparsers(dest="command")
    kanban_cli.build_parser(subparsers)
    ns = root.parse_args(
        [
            "kanban",
            "stxp-metrics-plan",
            "--report-json",
            str(report_path),
            "--json",
        ]
    )

    assert kanban_cli.kanban_command(ns) == 0
    out = json.loads(capsys.readouterr().out)

    assert out["phase"] == "controlled-pilot"
    assert out["metrics"]["projects_total"] == 1


def test_runner_plan_requires_repo_and_clean_worktree_for_implementers(tmp_path):
    repo = tmp_path / "hermes-agent"
    repo.mkdir()
    allowed = build_runner_plan(
        issue_id="STXP-930",
        title="Implement safe runner",
        runner_profile="stxp-codex-builder",
        project_policy="enabled",
        repo_paths=[str(repo)],
    )
    missing_repo = build_runner_plan(
        issue_id="STXP-931",
        title="Missing repo",
        runner_profile="stxp-codex-builder",
        project_policy="needs-project-map",
        repo_paths=[],
    )
    dirty = build_runner_plan(
        issue_id="STXP-932",
        title="Dirty repo",
        runner_profile="stxp-product-builder",
        project_policy="enabled",
        repo_paths=["/Users/dagago/projects/clients/PetNGo"],
        dirty_worktree=True,
    )
    no_code = build_runner_plan(
        issue_id="STXP-934",
        title="No code ops task",
        runner_profile="stxp-codex-builder",
        project_policy="no-code",
        repo_paths=["/Users/dagago/.hermes/hermes-agent"],
    )
    unknown = build_runner_plan(
        issue_id="STXP-935",
        title="Typo profile",
        runner_profile="stxp-codex-bulider",
        project_policy="enabled",
        repo_paths=["/Users/dagago/.hermes/hermes-agent"],
    )

    assert allowed.allowed is True
    assert allowed.branch is None
    assert "--worktree" in allowed.command
    assert " -q 'STXP-930: Implement safe runner'" in allowed.command
    assert "--prompt" not in allowed.command
    assert allowed.command.startswith(f"cd {repo} && hermes --profile stxp-codex-builder chat")
    assert allowed.worktree_path == str(repo / ".worktrees" / "hermes-<generated>")
    assert missing_repo.allowed is False
    assert "repo/runtime map required before implementation" in missing_repo.stop_conditions
    assert dirty.allowed is False
    assert "dirty worktree must be isolated or reconciled before runner starts" in dirty.stop_conditions
    assert no_code.allowed is False
    assert "project policy is no-code" in no_code.stop_conditions
    assert unknown.allowed is False
    assert "unknown runner profile: stxp-codex-bulider" in unknown.stop_conditions
    assert unknown.command is None


def test_runner_plan_rejects_invalid_mapped_repo_paths(tmp_path):
    stale = tmp_path / "missing-repo"
    relative = "relative/repo"

    stale_plan = build_runner_plan(
        issue_id="STXP-936",
        title="Stale repo",
        runner_profile="stxp-codex-builder",
        project_policy="enabled",
        repo_paths=[str(stale)],
    )
    relative_plan = build_runner_plan(
        issue_id="STXP-937",
        title="Relative repo",
        runner_profile="stxp-product-builder",
        project_policy="enabled",
        repo_paths=[relative],
    )

    assert stale_plan.allowed is False
    assert stale_plan.command is None
    assert any("repo path must be an existing absolute directory" in item for item in stale_plan.stop_conditions)
    assert relative_plan.allowed is False
    assert any(relative in item for item in relative_plan.stop_conditions)


def test_stxp_runner_plan_cli_renders_json(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))

    from hermes_cli import kanban as kanban_cli

    root = argparse.ArgumentParser()
    subparsers = root.add_subparsers(dest="command")
    kanban_cli.build_parser(subparsers)
    ns = root.parse_args(
        [
            "kanban",
            "stxp-runner-plan",
            "--issue-id",
            "STXP-933",
            "--title",
            "Implement runner CLI",
            "--runner-profile",
            "stxp-codex-builder",
            "--repo-path",
            "/Users/dagago/.hermes/hermes-agent",
            "--json",
        ]
    )

    assert kanban_cli.kanban_command(ns) == 0
    out = json.loads(capsys.readouterr().out)

    assert out["allowed"] is True
    assert out["required_labels"] == ["dispatch:queued"]


def test_readiness_apply_plan_adds_only_missing_available_labels():
    report = {
        "issues": [
            {
                "issue_id": "STXP-940",
                "required_labels": ["ready:auto-dispatch", "risk:production"],
            },
            {
                "issue_id": "STXP-941",
                "required_labels": ["ready:needs-human", "not-created"],
            },
        ]
    }

    plans = build_readiness_apply_plan(
        report,
        existing_labels_by_issue={"STXP-940": {"ready:auto-dispatch"}},
        available_labels={
            "ready:auto-dispatch": "label-1",
            "risk:production": "label-2",
            "ready:needs-human": "label-3",
        },
    )

    by_issue = {plan.issue_id: plan for plan in plans}
    assert by_issue["STXP-940"].labels_to_add == ("risk:production",)
    assert by_issue["STXP-940"].labels_to_remove == ()
    assert by_issue["STXP-941"].labels_to_add == ("ready:needs-human",)
    assert by_issue["STXP-941"].skipped_labels == ("not-created",)


def test_readiness_apply_plan_skips_when_available_label_index_is_empty():
    plans = build_readiness_apply_plan(
        {
            "issues": [
                {
                    "issue_id": "STXP-942",
                    "required_labels": ["ready:auto-dispatch", "risk:production"],
                }
            ]
        },
        available_labels={},
    )

    assert len(plans) == 1
    assert plans[0].labels_to_add == ()
    assert plans[0].skipped_labels == ("ready:auto-dispatch", "risk:production")


def test_readiness_apply_plan_skips_terminal_issues():
    plans = build_readiness_apply_plan(
        {
            "issues": [
                {
                    "issue_id": "STXP-942",
                    "state": "Done",
                    "state_type": "completed",
                    "required_labels": ["ready:needs-human"],
                },
                {
                    "issue_id": "STXP-943",
                    "state": {"name": "Canceled", "type": "canceled"},
                    "required_labels": ["ready:needs-human"],
                },
                {
                    "issue_id": "STXP-944",
                    "state": "Todo",
                    "state_type": "unstarted",
                    "required_labels": ["ready:auto-dispatch"],
                },
            ]
        },
        existing_labels_by_issue={
            "STXP-942": {"ready:auto-dispatch"},
            "STXP-943": {"ready:needs-human"},
        },
        available_labels={"ready:auto-dispatch": "label-auto", "ready:needs-human": "label-human"},
    )

    assert [plan.issue_id for plan in plans] == ["STXP-944"]
    assert plans[0].labels_to_add == ("ready:auto-dispatch",)


def test_apply_readiness_labels_merges_existing_label_ids(monkeypatch):
    from hermes_cli import stxp_readiness_apply

    calls: list[tuple[str, dict]] = []

    def fake_graphql(token, query, variables):
        calls.append((query, variables))
        if "labels(first:" in query:
            return {
                "team": {
                    "labels": {
                        "nodes": [
                            {"id": "label-ready", "name": "ready:auto-dispatch"},
                            {"id": "label-risk", "name": "risk:production"},
                        ],
                        "pageInfo": {"hasNextPage": False, "endCursor": None},
                    }
                }
            }
        if "issue(id:" in query:
            return {
                "issue": {
                    "id": "issue-uuid",
                    "identifier": "STXP-943",
                    "labels": {"nodes": [{"id": "label-existing", "name": "bot:linear-ops"}]},
                }
            }
        if "issueUpdate" in query:
            return {
                "issueUpdate": {
                    "success": True,
                    "issue": {
                        "id": variables["id"],
                        "identifier": "STXP-943",
                        "labels": {"nodes": []},
                    },
                }
            }
        raise AssertionError(query)

    monkeypatch.setattr(stxp_readiness_apply, "graphql", fake_graphql)

    result = apply_readiness_labels(
        "token",
        {
            "issues": [
                {
                    "issue_id": "STXP-943",
                    "required_labels": ["ready:auto-dispatch", "risk:production"],
                }
            ]
        },
        team_id="team-1",
        apply=True,
    )

    update_calls = [(query, variables) for query, variables in calls if "issueUpdate" in query]
    assert len(update_calls) == 1
    assert update_calls[0][1] == {
        "id": "issue-uuid",
        "input": {"labelIds": ["label-existing", "label-ready", "label-risk"]},
    }
    assert result["counts"]["labels_applied"] == 2
    assert result["counts"]["labels_removed"] == 0


def test_apply_readiness_labels_rejects_failed_issue_update(monkeypatch):
    from hermes_cli import stxp_readiness_apply

    def fake_graphql(token, query, variables):
        if "labels(first:" in query:
            return {
                "team": {
                    "labels": {
                        "nodes": [{"id": "label-ready", "name": "ready:auto-dispatch"}],
                        "pageInfo": {"hasNextPage": False, "endCursor": None},
                    }
                }
            }
        if "issue(id:" in query:
            return {
                "issue": {
                    "id": "issue-uuid",
                    "identifier": "STXP-943",
                    "labels": {"nodes": []},
                }
            }
        if "issueUpdate" in query:
            return {"issueUpdate": {"success": False, "issue": None}}
        raise AssertionError(query)

    monkeypatch.setattr(stxp_readiness_apply, "graphql", fake_graphql)

    with pytest.raises(RuntimeError, match="Linear issue label update failed"):
        apply_readiness_labels(
            "token",
            {"issues": [{"issue_id": "STXP-943", "required_labels": ["ready:auto-dispatch"]}]},
            team_id="team-1",
            apply=True,
        )


def test_apply_readiness_labels_does_not_update_when_live_labels_already_exist(monkeypatch):
    from hermes_cli import stxp_readiness_apply

    calls: list[tuple[str, dict]] = []

    def fake_graphql(token, query, variables):
        calls.append((query, variables))
        if "labels(first:" in query:
            return {
                "team": {
                    "labels": {
                        "nodes": [
                            {"id": "label-ready", "name": "ready:auto-dispatch"},
                            {"id": "label-risk", "name": "risk:production"},
                        ],
                        "pageInfo": {"hasNextPage": False, "endCursor": None},
                    }
                }
            }
        if "issue(id:" in query:
            return {
                "issue": {
                    "id": "issue-uuid",
                    "identifier": "STXP-944",
                    "labels": {
                        "nodes": [
                            {"id": "label-ready", "name": "ready:auto-dispatch"},
                            {"id": "label-risk", "name": "risk:production"},
                        ]
                    },
                }
            }
        if "issueUpdate" in query:
            raise AssertionError("idempotent readiness apply should not update Linear")
        raise AssertionError(query)

    monkeypatch.setattr(stxp_readiness_apply, "graphql", fake_graphql)

    result = apply_readiness_labels(
        "token",
        {
            "issues": [
                {
                    "issue_id": "STXP-944",
                    "required_labels": ["ready:auto-dispatch", "risk:production"],
                }
            ]
        },
        team_id="team-1",
        apply=True,
    )

    update_calls = [(query, variables) for query, variables in calls if "issueUpdate" in query]
    assert update_calls == []
    assert result["counts"]["labels_applied"] == 0
    assert result["counts"]["labels_already_present"] == 2
    assert result["counts"]["issues_unchanged"] == 1


def test_apply_readiness_labels_removes_stale_readiness_labels(monkeypatch):
    from hermes_cli import stxp_readiness_apply

    calls: list[tuple[str, dict]] = []

    def fake_graphql(token, query, variables):
        calls.append((query, variables))
        if "labels(first:" in query:
            return {
                "team": {
                    "labels": {
                        "nodes": [
                            {"id": "label-auto", "name": "ready:auto-dispatch"},
                            {"id": "label-human", "name": "ready:needs-human"},
                            {"id": "label-bot", "name": "bot:linear-ops"},
                        ],
                        "pageInfo": {"hasNextPage": False, "endCursor": None},
                    }
                }
            }
        if "issue(id:" in query:
            return {
                "issue": {
                    "id": "issue-uuid",
                    "identifier": "STXP-944",
                    "labels": {
                        "nodes": [
                            {"id": "label-auto", "name": "ready:auto-dispatch"},
                            {"id": "label-bot", "name": "bot:linear-ops"},
                        ]
                    },
                }
            }
        if "issueUpdate" in query:
            return {
                "issueUpdate": {
                    "success": True,
                    "issue": {
                        "id": variables["id"],
                        "identifier": "STXP-944",
                        "labels": {"nodes": []},
                    },
                }
            }
        raise AssertionError(query)

    monkeypatch.setattr(stxp_readiness_apply, "graphql", fake_graphql)

    result = apply_readiness_labels(
        "token",
        {
            "issues": [
                {
                    "issue_id": "STXP-944",
                    "required_labels": ["ready:needs-human", "bot:linear-ops"],
                }
            ]
        },
        team_id="team-1",
        existing_labels_by_issue={"STXP-944": {"ready:auto-dispatch", "bot:linear-ops"}},
        apply=True,
    )

    update_calls = [(query, variables) for query, variables in calls if "issueUpdate" in query]
    assert update_calls[0][1] == {
        "id": "issue-uuid",
        "input": {"labelIds": ["label-bot", "label-human"]},
    }
    plan = result["plans"][0]
    assert plan["labels_to_remove"] == ("ready:auto-dispatch",)
    assert result["removed"] == [{"issue_id": "STXP-944", "label": "ready:auto-dispatch"}]
    assert result["counts"]["labels_removed"] == 1


def test_readiness_apply_cli_uses_snapshot_team_id(monkeypatch, tmp_path, capsys):
    from hermes_cli import stxp_readiness_apply

    report_path = tmp_path / "report.json"
    snapshot_path = tmp_path / "snapshot.json"
    report_path.write_text(json.dumps({"issues": [], "projects": [], "queue": [], "refused": []}), encoding="utf-8")
    snapshot_path.write_text(
        json.dumps(
            {
                "team": {"id": "team-from-snapshot", "key": "STXP"},
                "issues": [],
            }
        ),
        encoding="utf-8",
    )
    observed: dict[str, str] = {}

    monkeypatch.setattr(stxp_readiness_apply, "linear_token", lambda: "token")

    def fake_apply(token, report, *, team_id, existing_labels_by_issue=None, apply=False, limit=None):
        observed["team_id"] = team_id
        return {
            "apply": apply,
            "counts": {
                "issues_with_missing_labels": 0,
                "all_issues_with_missing_labels": 0,
                "complete_scan": True,
                "labels_to_add": 0,
                "labels_to_remove": 0,
                "labels_skipped": 0,
                "labels_applied": 0,
                "labels_already_present": 0,
                "labels_removed": 0,
                "labels_already_absent": 0,
            },
        }

    monkeypatch.setattr(stxp_readiness_apply, "apply_readiness_labels", fake_apply)

    assert (
        stxp_readiness_apply.main(
            [
                "--report-json",
                str(report_path),
                "--snapshot-json",
                str(snapshot_path),
                "--out-dir",
                str(tmp_path / "out"),
                "--json",
            ]
        )
        == 0
    )
    out = json.loads(capsys.readouterr().out)

    assert observed["team_id"] == "team-from-snapshot"
    assert out["team_id"] == "team-from-snapshot"


def test_activation_plan_defaults_to_human_required_controlled_pilot():
    report = {
        "projects": [{"name": "HERMES"}],
        "issues": [{"issue_id": "STXP-950", "readiness_label": "ready:auto-dispatch"}],
        "queue": [{"issue_id": "STXP-950"}],
        "refused": [],
    }

    plan = plan_activation(ActivationConfig(), report=report)

    assert plan.allowed is False
    assert plan.phase == "controlled-pilot"
    assert "Diego/human approval missing" in plan.blockers
    assert "global dispatch kill switch is off" in plan.blockers
    assert plan.kill_switch_proof["dry_run_allowed"] is True
    assert plan.kill_switch_proof["live_dispatch_allowed"] is False
    assert plan.kill_switch_proof["worker_done_transition_allowed"] is False
    assert plan.report_summary["issues"] == 1
    assert all(job["enabled"] is False for job in plan.cron_jobs)


def test_activation_request_renders_human_gate_packet():
    request = build_activation_request(
        ActivationConfig(
            reviewer_accepted_controlled_pilot=True,
            linear_evidence_reliable=True,
        ),
        report={
            "projects": [{"name": "HERMES"}],
            "issues": [{"issue_id": "STXP-951", "project": "HERMES", "readiness_label": "ready:auto-dispatch"}],
            "queue": [{"issue_id": "STXP-951", "project": "HERMES"}],
            "refused": [],
        },
        blocker_issue="STXP-415",
    )

    assert request.blocker_issue == "STXP-415"
    assert request.activation_plan["allowed"] is False
    assert "Diego/human approval missing" in request.current_truth["blockers"]
    assert request.current_truth["slack_channel_routes"]["routes"] == 1
    assert request.current_truth["slack_channel_routes"]["missing"] == 1
    assert any("--apply-cron" in command for command in request.guarded_commands)

    markdown = render_activation_request_markdown(request)

    assert "Activation blocker: STXP-415" in markdown
    assert "missing Slack routes: `1`" in markdown
    assert "whether 1 missing project channel routes" in markdown
    assert "Worker agents end at `In Review`" in markdown


def test_activation_request_keeps_display_sentinel_out_of_guarded_commands(monkeypatch):
    from hermes_cli import stxp_activation

    monkeypatch.setattr(stxp_activation, "_activation_flags", lambda config: ())

    request = stxp_activation.build_activation_request(ActivationConfig())

    assert request.current_truth["current_flags"] == "<no approval flags set>"
    assert "<no approval flags set>" not in request.guarded_commands[0]
    assert request.guarded_commands[0].endswith("stxp-activation-plan --json")


def test_activation_request_guarded_commands_are_runnable_shell_words():
    import shlex

    request = build_activation_request(ActivationConfig())

    assert "--linear-only-reporting-approved" in request.current_truth["required_approval_flags"]
    assert "<" not in request.current_truth["required_approval_flags"]
    assert " or " not in request.current_truth["required_approval_flags"]
    for command in request.guarded_commands:
        parts = shlex.split(command)
        assert "or" not in parts
        assert "<N>" not in parts
        assert "<USD>" not in parts


def test_activation_plan_allows_global_live_only_with_explicit_gates():
    plan = plan_activation(
        ActivationConfig(
            human_approved=True,
            reviewer_accepted_controlled_pilot=True,
            linear_evidence_reliable=True,
            global_dispatch_enabled=True,
            dry_run_only=False,
            cron_enabled=True,
            slack_webhook_configured=True,
            max_concurrent_workers=2,
            daily_budget_usd=25.0,
        )
    )

    assert plan.allowed is True
    assert plan.phase == "global-live"
    assert plan.blockers == ()
    assert plan.scheduler_policy["global_dispatch_enabled"] is True
    assert all(job["enabled"] is True for job in plan.cron_jobs[:3])
    assert "--deliver-slack" in plan.cron_jobs[1]["command"]
    assert "--deliver-slack" in plan.cron_jobs[2]["command"]
    assert "--commit-linear-evidence" in plan.cron_jobs[1]["command"]
    assert "--commit-linear-evidence" in plan.cron_jobs[2]["command"]
    assert "--linear-evidence-committed" not in plan.cron_jobs[1]["command"]
    assert "--linear-evidence-committed" not in plan.cron_jobs[2]["command"]
    assert plan.cron_jobs[-1]["enabled"] is False


def test_activation_plan_allows_approved_linear_only_reporting():
    plan = plan_activation(
        ActivationConfig(
            human_approved=True,
            reviewer_accepted_controlled_pilot=True,
            linear_evidence_reliable=True,
            global_dispatch_enabled=True,
            dry_run_only=False,
            cron_enabled=True,
            linear_only_reporting_approved=True,
            max_concurrent_workers=2,
            daily_budget_usd=25.0,
        )
    )

    assert plan.allowed is True
    assert plan.phase == "global-live"
    assert "Slack webhook is not configured" not in plan.blockers
    assert "Slack webhook missing; operating in approved Linear-only reporting mode" in plan.warnings
    assert "--commit-linear-evidence" in plan.cron_jobs[1]["command"]
    assert "--linear-evidence-issue STXP-304" in plan.cron_jobs[1]["command"]
    assert "--deliver-slack" not in plan.cron_jobs[1]["command"]
    assert plan.config["linear_only_reporting_approved"] is True


def test_activation_plan_blocks_global_live_without_explicit_budget():
    plan = plan_activation(
        ActivationConfig(
            human_approved=True,
            reviewer_accepted_controlled_pilot=True,
            linear_evidence_reliable=True,
            global_dispatch_enabled=True,
            dry_run_only=False,
            cron_enabled=True,
            slack_webhook_configured=True,
            max_concurrent_workers=2,
        )
    )

    assert plan.allowed is False
    assert plan.phase == "controlled-pilot"
    assert "daily_budget_usd must be greater than zero" in plan.blockers
    assert all(job["enabled"] is False for job in plan.cron_jobs)


def test_scheduler_cron_jobs_are_no_agent_receipts(monkeypatch, tmp_path):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    jobs = build_scheduler_cron_jobs()

    assert jobs[0].name == "stxp-linear-snapshot-classifier"
    assert all(job.no_agent for job in jobs)
    assert all(" -m hermes_cli." in job.command for job in jobs)
    assert all("scripts/stxp_" not in job.command for job in jobs)
    assert all("--linear-evidence-committed" not in job.command for job in jobs)
    assert "HERMES_REPO_ROOT=" in jobs[0].command
    assert 'export PYTHONPATH="$HERMES_REPO_ROOT${PYTHONPATH:+:$PYTHONPATH}"' in jobs[0].command
    assert " -m hermes_cli.stxp_linear_snapshot" in jobs[0].command
    assert '"${HERMES_HOME:-$HOME/.hermes}/stxp-execution-os/snapshots"' in jobs[0].command
    assert '"${HERMES_HOME:-$HOME/.hermes}/stxp-execution-os/snapshots"' in jobs[1].command
    assert jobs[2].profile == "stxp-linear-ops"
    assert jobs[-1].enabled is False


def test_scheduler_cron_jobs_quote_paths_with_spaces():
    jobs = build_scheduler_cron_jobs(
        reports_dir=Path("/tmp/hermes home/stxp snapshots"),
        receipts_dir=Path("/tmp/hermes home/stxp receipts"),
    )

    assert "--out-dir '/tmp/hermes home/stxp snapshots'" in jobs[0].command
    assert "--reports-dir '/tmp/hermes home/stxp snapshots'" in jobs[1].command
    assert "--out-dir '/tmp/hermes home/stxp receipts'" in jobs[1].command


def test_scheduler_cron_python_fallback_accepts_stable_venv_layout(tmp_path):
    from hermes_cli import stxp_activation

    python_path = tmp_path / "venv" / "bin" / "python"
    python_path.parent.mkdir(parents=True)
    python_path.write_text("#!/usr/bin/env python\n", encoding="utf-8")

    assert stxp_activation._stable_python(tmp_path) == python_path


def test_scheduler_cron_ignores_stale_stable_checkout_without_stxp_modules(monkeypatch, tmp_path):
    fake_home = tmp_path / "home"
    stale_checkout = fake_home / ".hermes" / "hermes-agent" / "hermes_cli"
    stale_checkout.mkdir(parents=True)
    current_repo = tmp_path / "current-worktree"
    (current_repo / "hermes_cli").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(fake_home))

    jobs = build_scheduler_cron_jobs(repo_root=current_repo, enabled=True, deliver_slack=False)

    assert f'HERMES_REPO_ROOT="${{HERMES_REPO_ROOT:-{current_repo}}}"' in jobs[0].command
    assert str(fake_home / ".hermes" / "hermes-agent") not in jobs[0].command


def test_scheduler_cron_linear_only_mode_commits_linear_evidence_without_slack():
    jobs = build_scheduler_cron_jobs(enabled=True, deliver_slack=False)

    assert "--commit-linear-evidence" in jobs[1].command
    assert "--linear-evidence-issue STXP-304" in jobs[1].command
    assert "--deliver-slack" not in jobs[1].command


def test_cron_install_plan_writes_scripts_but_refuses_cron_when_activation_blocked(tmp_path):
    _seed_stxp_profiles(tmp_path)
    plan = build_cron_install_plan(
        ActivationConfig(
            reviewer_accepted_controlled_pilot=True,
            linear_evidence_reliable=True,
        ),
        current_jobs=[],
        scripts_dir=tmp_path,
    )

    assert plan.activation_allowed is False
    assert plan.apply_cron_allowed is False
    assert plan.counts["write-script-only"] == 4

    result = apply_cron_install_plan(plan, apply_scripts=True, apply_cron=True)

    assert result.applied_scripts is True
    assert result.applied_cron is False
    assert "activation gate is not allowed" in result.refused[0]
    assert len(result.scripts_written) == 4
    script_body = (
        tmp_path / "profiles" / "stxp-linear-ops" / "scripts" / "stxp" / "stxp-linear-snapshot-classifier.sh"
    ).read_text(encoding="utf-8")
    assert MANAGED_MARKER in script_body
    assert "-m hermes_cli.stxp_linear_snapshot --out-dir" in script_body
    assert "--json" in script_body
    assert all("/profiles/" in path for path in result.scripts_written)


def test_cron_install_can_pause_existing_jobs_when_activation_blocked(monkeypatch, tmp_path):
    import cron.jobs as cron_jobs

    _seed_stxp_profiles(tmp_path)
    paused: list[str] = []
    created: list[str] = []

    monkeypatch.setattr(cron_jobs, "create_job", lambda **kwargs: created.append(kwargs) or {"id": "created"})
    monkeypatch.setattr(cron_jobs, "update_job", lambda job_id, updates: None)
    monkeypatch.setattr(cron_jobs, "resume_job", lambda job_id: None)
    monkeypatch.setattr(cron_jobs, "pause_job", lambda job_id, reason=None: paused.append(job_id))

    plan = build_cron_install_plan(
        ActivationConfig(
            reviewer_accepted_controlled_pilot=True,
            linear_evidence_reliable=True,
        ),
        current_jobs=[
            {
                "id": "existing-snapshot",
                "name": "stxp-linear-snapshot-classifier",
                "enabled": True,
            }
        ],
        scripts_dir=tmp_path,
    )

    assert plan.counts["pause"] == 1

    result = apply_cron_install_plan(plan, apply_scripts=True, apply_cron=True)

    assert paused == ["existing-snapshot"]
    assert created == []
    assert result.jobs_paused == ("existing-snapshot",)
    assert result.applied_cron is False
    assert "activation gate is not allowed" in result.refused[0]


def test_cron_install_default_scripts_dir_uses_active_hermes_home(monkeypatch, tmp_path):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "active-home"))

    plan = build_cron_install_plan(
        ActivationConfig(
            reviewer_accepted_controlled_pilot=True,
            linear_evidence_reliable=True,
        ),
        current_jobs=[],
    )

    first = plan.jobs[0]

    assert first["script_path"].startswith(str(tmp_path / "active-home" / "profiles" / "stxp-linear-ops"))


def test_cron_install_default_scripts_dir_uses_root_from_named_profile(monkeypatch, tmp_path):
    root = tmp_path / "root"
    monkeypatch.setenv("HERMES_HOME", str(root / "profiles" / "coder"))

    plan = build_cron_install_plan(
        ActivationConfig(
            reviewer_accepted_controlled_pilot=True,
            linear_evidence_reliable=True,
        ),
        current_jobs=[],
    )

    first = plan.jobs[0]

    assert first["script_path"].startswith(str(root / "profiles" / "stxp-linear-ops" / "scripts"))
    assert "/profiles/coder/profiles/" not in first["script_path"]


def test_readiness_default_out_dir_uses_active_hermes_home(monkeypatch, tmp_path):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))

    from hermes_cli import stxp_readiness_apply

    assert stxp_readiness_apply.resolve_out_dir(None) == tmp_path / "home" / "stxp-execution-os" / "readiness"


def test_cron_install_plan_enables_jobs_only_after_activation_gates(tmp_path):
    _seed_stxp_profiles(tmp_path)
    plan = build_cron_install_plan(
        ActivationConfig(
            human_approved=True,
            reviewer_accepted_controlled_pilot=True,
            linear_evidence_reliable=True,
            global_dispatch_enabled=True,
            dry_run_only=False,
            cron_enabled=True,
            slack_webhook_configured=True,
            max_concurrent_workers=2,
            daily_budget_usd=25.0,
        ),
        current_jobs=[],
        scripts_dir=tmp_path,
    )

    assert plan.activation_allowed is True
    assert plan.apply_cron_allowed is True
    assert plan.counts["create"] == 3
    assert plan.counts["write-script-only"] == 1
    first = plan.jobs[0]
    assert first["desired_enabled"] is True
    assert first["script_path"].startswith(str(tmp_path / "profiles" / "stxp-linear-ops" / "scripts"))
    assert "--script stxp/stxp-linear-snapshot-classifier.sh" in first["create_command"]
    assert plan.jobs[-1]["desired_enabled"] is False


def test_cron_install_refuses_stale_wrapper_scripts(monkeypatch, tmp_path):
    import cron.jobs as cron_jobs

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    _seed_stxp_profiles(tmp_path)
    created: list[dict] = []
    monkeypatch.setattr(cron_jobs, "create_job", lambda **kwargs: created.append(kwargs) or {"id": "created"})
    monkeypatch.setattr(cron_jobs, "update_job", lambda job_id, updates: None)
    monkeypatch.setattr(cron_jobs, "resume_job", lambda job_id: None)
    monkeypatch.setattr(cron_jobs, "pause_job", lambda job_id, reason=None: None)

    plan = build_cron_install_plan(
        ActivationConfig(
            human_approved=True,
            reviewer_accepted_controlled_pilot=True,
            linear_evidence_reliable=True,
            global_dispatch_enabled=True,
            dry_run_only=False,
            cron_enabled=True,
            slack_webhook_configured=True,
            max_concurrent_workers=2,
            daily_budget_usd=25.0,
        ),
        current_jobs=[],
    )
    for job in plan.jobs:
        if job["desired_enabled"]:
            path = Path(job["script_path"])
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("#!/usr/bin/env bash\n# stale wrapper\n", encoding="utf-8")

    result = apply_cron_install_plan(plan, apply_scripts=False, apply_cron=True)

    assert result.applied_cron is False
    assert created == []
    assert any("wrapper script content mismatch" in item for item in result.refused)
    assert any("stale" in item for item in result.refused)


def test_cron_install_refuses_cron_when_custom_scripts_dir_would_not_resolve(monkeypatch, tmp_path):
    import cron.jobs as cron_jobs

    _seed_stxp_profiles(tmp_path)
    monkeypatch.setattr(cron_jobs, "create_job", lambda **kwargs: pytest.fail("cron create should be refused"))
    plan = build_cron_install_plan(
        ActivationConfig(
            human_approved=True,
            reviewer_accepted_controlled_pilot=True,
            linear_evidence_reliable=True,
            global_dispatch_enabled=True,
            dry_run_only=False,
            cron_enabled=True,
            slack_webhook_configured=True,
            max_concurrent_workers=2,
            daily_budget_usd=25.0,
        ),
        current_jobs=[],
        scripts_dir=tmp_path,
    )

    result = apply_cron_install_plan(plan, apply_scripts=True, apply_cron=True)

    assert result.applied_scripts is True
    assert result.applied_cron is False
    assert result.jobs_created == ()
    assert any("wrapper scripts are outside active profile script roots" in item for item in result.refused)


def _seed_stxp_profiles(root: Path) -> None:
    for profile in ("stxp-linear-ops", "stxp-slack-reporter"):
        profile_dir = root / "profiles" / profile
        profile_dir.mkdir(parents=True, exist_ok=True)
        (profile_dir / "SOUL.md").write_text(f"# {profile}\n", encoding="utf-8")


def test_cron_install_refuses_to_create_hollow_profiles(tmp_path):
    plan = build_cron_install_plan(
        ActivationConfig(
            human_approved=True,
            reviewer_accepted_controlled_pilot=True,
            linear_evidence_reliable=True,
            global_dispatch_enabled=True,
            dry_run_only=False,
            cron_enabled=True,
            slack_webhook_configured=True,
            max_concurrent_workers=1,
            daily_budget_usd=10.0,
        ),
        current_jobs=[],
        scripts_dir=tmp_path,
    )

    result = apply_cron_install_plan(plan, apply_scripts=True, apply_cron=True)

    assert result.applied_scripts is False
    assert result.applied_cron is False
    assert any("required Hermes profiles missing or not initialized" in item for item in result.refused)
    assert not (tmp_path / "profiles" / "stxp-linear-ops").exists()
    assert result.jobs_created == ()


def test_cron_install_rejects_profiles_with_only_scripts_dir(tmp_path):
    for profile in ("stxp-linear-ops", "stxp-slack-reporter"):
        (tmp_path / "profiles" / profile / "scripts").mkdir(parents=True)
    plan = build_cron_install_plan(
        ActivationConfig(
            human_approved=True,
            reviewer_accepted_controlled_pilot=True,
            linear_evidence_reliable=True,
            global_dispatch_enabled=True,
            dry_run_only=False,
            cron_enabled=True,
            slack_webhook_configured=True,
            max_concurrent_workers=1,
            daily_budget_usd=10.0,
        ),
        current_jobs=[],
        scripts_dir=tmp_path,
    )

    result = apply_cron_install_plan(plan, apply_scripts=True, apply_cron=True)

    assert result.applied_scripts is False
    assert result.jobs_created == ()
    assert any("missing or not initialized" in item for item in result.refused)


def test_linear_snapshot_token_loads_hermes_dotenv(monkeypatch, tmp_path):
    from hermes_cli import stxp_linear_snapshot

    home = tmp_path / "home"
    home.mkdir()
    (home / ".env").write_text("LINEAR_API_KEY=dotenv-linear-token\n", encoding="utf-8")
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.delenv("LINEAR_API_KEY", raising=False)
    monkeypatch.delenv("LINEAR_TOKEN", raising=False)
    monkeypatch.setattr(
        stxp_linear_snapshot.subprocess,
        "run",
        lambda *args, **kwargs: pytest.fail("keychain should not be consulted when dotenv has token"),
    )

    assert stxp_linear_snapshot._linear_token() == "dotenv-linear-token"


def test_linear_snapshot_token_fails_closed_without_keychain(monkeypatch, tmp_path):
    from hermes_cli import stxp_linear_snapshot

    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("LINEAR_API_KEY", raising=False)
    monkeypatch.delenv("LINEAR_TOKEN", raising=False)
    monkeypatch.setattr(stxp_linear_snapshot.platform, "system", lambda: "Linux")
    monkeypatch.setattr(stxp_linear_snapshot.shutil, "which", lambda name: None)
    monkeypatch.setattr(
        stxp_linear_snapshot.subprocess,
        "run",
        lambda *args, **kwargs: pytest.fail("keychain should not be consulted outside macOS"),
    )

    with pytest.raises(RuntimeError, match="missing Linear token"):
        stxp_linear_snapshot._linear_token()


def test_linear_bootstrap_token_loads_root_dotenv_for_profile_home(monkeypatch, tmp_path):
    root = tmp_path / "root"
    profile = root / "profiles" / "stxp-linear-ops"
    profile.mkdir(parents=True)
    (root / ".env").write_text("LINEAR_TOKEN=dotenv-root-token\n", encoding="utf-8")
    monkeypatch.setenv("HERMES_HOME", str(profile))
    monkeypatch.delenv("LINEAR_API_KEY", raising=False)
    monkeypatch.delenv("LINEAR_TOKEN", raising=False)
    monkeypatch.setattr(
        stxp_linear_bootstrap.subprocess,
        "run",
        lambda *args, **kwargs: pytest.fail("keychain should not be consulted when root dotenv has token"),
    )

    assert stxp_linear_bootstrap.linear_token() == "dotenv-root-token"


def test_linear_bootstrap_token_fails_closed_without_keychain(monkeypatch, tmp_path):
    from hermes_cli import stxp_linear_bootstrap

    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("LINEAR_API_KEY", raising=False)
    monkeypatch.delenv("LINEAR_TOKEN", raising=False)
    monkeypatch.setattr(stxp_linear_bootstrap.platform, "system", lambda: "Linux")
    monkeypatch.setattr(stxp_linear_bootstrap.shutil, "which", lambda name: None)
    monkeypatch.setattr(
        stxp_linear_bootstrap.subprocess,
        "run",
        lambda *args, **kwargs: pytest.fail("keychain should not be consulted outside macOS"),
    )

    with pytest.raises(RuntimeError, match="missing Linear token"):
        stxp_linear_bootstrap.linear_token()


def test_stxp_activation_plan_cli_renders_json(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    report_path = tmp_path / "report.json"
    report_path.write_text(
        json.dumps(
            {
                "projects": [{"name": "HERMES"}],
                "issues": [{"issue_id": "STXP-960", "readiness_label": "ready:auto-dispatch"}],
                "queue": [{"issue_id": "STXP-960"}],
                "refused": [],
            }
        ),
        encoding="utf-8",
    )

    from hermes_cli import kanban as kanban_cli

    root = argparse.ArgumentParser()
    subparsers = root.add_subparsers(dest="command")
    kanban_cli.build_parser(subparsers)
    ns = root.parse_args(
        [
            "kanban",
            "stxp-activation-plan",
            "--report-json",
            str(report_path),
            "--reviewer-accepted-controlled-pilot",
            "--linear-evidence-reliable",
            "--json",
        ]
    )

    assert kanban_cli.kanban_command(ns) == 0
    out = json.loads(capsys.readouterr().out)

    assert out["phase"] == "controlled-pilot"
    assert out["allowed"] is False
    assert "Diego/human approval missing" in out["blockers"]
    assert out["report_summary"]["queue"] == 1


def test_stxp_activation_request_cli_renders_markdown(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    report_path = tmp_path / "report.json"
    report_path.write_text(
        json.dumps(
            {
                "projects": [{"name": "HERMES"}],
                "issues": [{"issue_id": "STXP-961", "readiness_label": "ready:auto-dispatch"}],
                "queue": [{"issue_id": "STXP-961"}],
                "refused": [],
            }
        ),
        encoding="utf-8",
    )

    from hermes_cli import kanban as kanban_cli

    root = argparse.ArgumentParser()
    subparsers = root.add_subparsers(dest="command")
    kanban_cli.build_parser(subparsers)
    ns = root.parse_args(
        [
            "kanban",
            "stxp-activation-request",
            "--report-json",
            str(report_path),
            "--reviewer-accepted-controlled-pilot",
            "--linear-evidence-reliable",
            "--blocker-issue",
            "STXP-415",
        ]
    )

    assert kanban_cli.kanban_command(ns) == 0
    out = capsys.readouterr().out

    assert "Activation blocker: STXP-415" in out
    assert "Diego/human approval missing" in out
    assert "--apply-cron" in out


def test_stxp_cron_install_plan_cli_renders_json(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    import cron.jobs as cron_jobs

    monkeypatch.setattr(cron_jobs, "list_jobs", lambda include_disabled=False: [])

    from hermes_cli import kanban as kanban_cli

    root = argparse.ArgumentParser()
    subparsers = root.add_subparsers(dest="command")
    kanban_cli.build_parser(subparsers)
    ns = root.parse_args(
        [
            "kanban",
            "stxp-cron-install-plan",
            "--scripts-dir",
            str(tmp_path / "scripts"),
            "--reviewer-accepted-controlled-pilot",
            "--linear-evidence-reliable",
            "--json",
        ]
    )

    assert kanban_cli.kanban_command(ns) == 0
    out = json.loads(capsys.readouterr().out)

    assert out["plan"]["activation_phase"] == "controlled-pilot"
    assert out["plan"]["apply_cron_allowed"] is False
    assert out["plan"]["counts"]["write-script-only"] == 4


def _audit_fixture_payloads():
    report = {
        "projects": [
            {"name": "HERMES", "policy": "enabled"},
            {"name": "Fer Cantú", "policy": "needs-project-map"},
        ],
        "issues": [
            {"issue_id": "STXP-970", "readiness_label": "ready:auto-dispatch"},
            {"issue_id": "STXP-971", "readiness_label": "ready:review-only"},
        ],
        "queue": [{"issue_id": "STXP-970"}],
        "refused": [{"issue_id": "STXP-971"}],
    }
    bootstrap = {
        "plan": {
            "contract": {
                "blocked_state_present": True,
                "blocked_fallback_ready": True,
            },
            "counts": {
                "labels_missing": 0,
                "states_missing": 0,
                "custom_views_missing": 0,
            },
        }
    }
    readiness = {
        "counts": {
            "issues_with_missing_labels": 2,
            "complete_scan": True,
            "labels_to_add": 3,
            "labels_to_remove": 0,
            "labels_skipped": 0,
            "labels_applied": 3,
            "labels_already_present": 0,
            "labels_removed": 0,
            "labels_already_absent": 0,
        }
    }
    runner = {
        "mode": "controlled-sandbox-no-dispatch",
        "receipts": [
            {"returncode": 0, "stdout": {"runner_profile": "stxp-codex-builder"}},
            {"returncode": 0, "stdout": {"runner_profile": "stxp-research-scout"}},
            {"returncode": 0, "stdout": {"runner_profile": "stxp-reviewer"}},
        ],
    }
    scheduler = {
        "tick": {
            "actions": ["classifier_snapshot_loaded", "review_queue_scanned", "slack_digest_planned"],
            "delivery": {"fallback_to_linear": True, "reason": "missing Slack webhook"},
            "digest": {
                "summary": {
                    "channel_routes": 2,
                    "channel_routes_configured": 1,
                    "channel_routes_missing": 1,
                },
                "channel_routes": [
                    {
                        "project": "HERMES",
                        "target_channel": "#stxp-hermes",
                        "configured": True,
                        "recommended_channel": "#stxp-hermes",
                    },
                    {
                        "project": "Fer Cantú",
                        "target_channel": "#sitioexpress-agent-ops",
                        "configured": False,
                        "recommended_channel": "#stxp-fer-cantu",
                    },
                ],
            },
        }
    }
    cron_install = {
        "plan": {
            "activation_phase": "controlled-pilot",
            "apply_cron_allowed": False,
            "jobs": [
                {"name": "stxp-linear-snapshot-classifier", "desired_enabled": False},
                {"name": "stxp-review-and-slack-digest-tick", "desired_enabled": False},
                {"name": "stxp-daily-autonomy-digest", "desired_enabled": False},
                {"name": "stxp-controlled-dispatch-gate", "desired_enabled": False},
            ],
        },
        "apply": {
            "applied_scripts": True,
            "applied_cron": False,
            "refused": ["cron apply refused: activation gate is not allowed"],
            "scripts_written": [
                "/tmp/stxp-linear-snapshot-classifier.sh",
                "/tmp/stxp-review-and-slack-digest-tick.sh",
                "/tmp/stxp-daily-autonomy-digest.sh",
                "/tmp/stxp-controlled-dispatch-gate.sh",
            ],
            "jobs_created": [],
            "jobs_updated": [],
            "jobs_resumed": [],
        },
    }
    return report, bootstrap, readiness, runner, scheduler, cron_install


def test_completion_audit_reports_human_gated_when_only_activation_is_blocked():
    report, bootstrap, readiness, runner, scheduler, cron_install = _audit_fixture_payloads()

    audit = audit_completion(
        report=report,
        bootstrap=bootstrap,
        readiness_receipt=readiness,
        runner_receipt=runner,
        scheduler_receipt=scheduler,
        cron_install_receipt=cron_install,
        activation_config=ActivationConfig(
            reviewer_accepted_controlled_pilot=True,
            linear_evidence_reliable=True,
        ),
        phase_evidence_issues=PHASE_ISSUES,
    )

    assert audit.outcome == "human_gated"
    assert audit.summary["missing"] == 0
    assert audit.summary["gated"] == 1
    assert audit.summary["verified"] == 11
    assert audit.items[-1]["key"] == "global_activation"
    assert audit.items[-1]["status"] == "gated"
    assert any(item["key"] == "cron_install_bridge" and item["status"] == "verified" for item in audit.items)
    assert any(item["key"] == "project_slack_routing" and item["status"] == "verified" for item in audit.items)


def test_completion_audit_accepts_scheduler_cli_tick_shape():
    report, bootstrap, readiness, runner, scheduler, cron_install = _audit_fixture_payloads()

    audit = audit_completion(
        report=report,
        bootstrap=bootstrap,
        readiness_receipt=readiness,
        runner_receipt=runner,
        scheduler_receipt=scheduler["tick"],
        cron_install_receipt=cron_install,
        activation_config=ActivationConfig(
            reviewer_accepted_controlled_pilot=True,
            linear_evidence_reliable=True,
        ),
        phase_evidence_issues=PHASE_ISSUES,
    )

    assert audit.outcome == "human_gated"
    assert any(item["key"] == "slack_scheduler" and item["status"] == "verified" for item in audit.items)
    assert any(item["key"] == "project_slack_routing" and item["status"] == "verified" for item in audit.items)


def test_completion_audit_accepts_idempotent_readiness_receipts():
    report, bootstrap, readiness, runner, scheduler, cron_install = _audit_fixture_payloads()
    readiness = json.loads(json.dumps(readiness))
    readiness["counts"].update(
        {
            "issues_with_missing_labels": 0,
            "labels_to_add": 0,
            "labels_skipped": 0,
            "labels_applied": 0,
        }
    )

    audit = audit_completion(
        report=report,
        bootstrap=bootstrap,
        readiness_receipt=readiness,
        runner_receipt=runner,
        scheduler_receipt=scheduler,
        cron_install_receipt=cron_install,
        activation_config=ActivationConfig(
            reviewer_accepted_controlled_pilot=True,
            linear_evidence_reliable=True,
        ),
        phase_evidence_issues=PHASE_ISSUES,
    )

    readiness_item = next(item for item in audit.items if item["key"] == "readiness_backfill")

    assert readiness_item["status"] == "verified"


def test_completion_audit_rejects_limited_readiness_receipts():
    report, bootstrap, readiness, runner, scheduler, cron_install = _audit_fixture_payloads()
    readiness = json.loads(json.dumps(readiness))
    readiness["counts"].update(
        {
            "issues_with_missing_labels": 1,
            "all_issues_with_missing_labels": 2,
            "complete_scan": False,
            "labels_to_add": 1,
            "labels_applied": 1,
        }
    )

    audit = audit_completion(
        report=report,
        bootstrap=bootstrap,
        readiness_receipt=readiness,
        runner_receipt=runner,
        scheduler_receipt=scheduler,
        cron_install_receipt=cron_install,
        activation_config=ActivationConfig(
            reviewer_accepted_controlled_pilot=True,
            linear_evidence_reliable=True,
        ),
        phase_evidence_issues=PHASE_ISSUES,
    )

    readiness_item = next(item for item in audit.items if item["key"] == "readiness_backfill")

    assert readiness_item["status"] == "missing"
    assert any("complete_scan=False" in item for item in readiness_item["evidence"])


def test_completion_audit_rejects_readiness_receipts_without_scan_proof():
    report, bootstrap, readiness, runner, scheduler, cron_install = _audit_fixture_payloads()
    readiness = json.loads(json.dumps(readiness))
    readiness["counts"].pop("complete_scan", None)

    audit = audit_completion(
        report=report,
        bootstrap=bootstrap,
        readiness_receipt=readiness,
        runner_receipt=runner,
        scheduler_receipt=scheduler,
        cron_install_receipt=cron_install,
        activation_config=ActivationConfig(
            reviewer_accepted_controlled_pilot=True,
            linear_evidence_reliable=True,
        ),
        phase_evidence_issues=PHASE_ISSUES,
    )

    readiness_item = next(item for item in audit.items if item["key"] == "readiness_backfill")

    assert readiness_item["status"] == "missing"
    assert any("complete_scan=False" in item for item in readiness_item["evidence"])


def test_completion_audit_handles_raw_runner_stdout_strings():
    report, bootstrap, readiness, runner, scheduler, cron_install = _audit_fixture_payloads()
    runner = {
        "mode": "subprocess-receipts",
        "receipts": [
            {"returncode": 0, "stdout": json.dumps({"runner_profile": "stxp-codex-builder"})},
            {"returncode": 0, "stdout": "plain output without normalized runner profile"},
            {"returncode": 0, "stdout": json.dumps({"runner_profile": "stxp-reviewer"})},
        ],
    }

    audit = audit_completion(
        report=report,
        bootstrap=bootstrap,
        readiness_receipt=readiness,
        runner_receipt=runner,
        scheduler_receipt=scheduler,
        cron_install_receipt=cron_install,
        activation_config=ActivationConfig(
            reviewer_accepted_controlled_pilot=True,
            linear_evidence_reliable=True,
        ),
        phase_evidence_issues=PHASE_ISSUES,
    )

    runner_item = next(item for item in audit.items if item["key"] == "runner_adapters")
    assert runner_item["status"] == "missing"
    assert any("successful_lanes=2" in item for item in runner_item["evidence"])
    assert any("raw_successful_receipts=3" in item for item in runner_item["evidence"])


def test_completion_audit_requires_distinct_runner_lanes():
    report, bootstrap, readiness, runner, scheduler, cron_install = _audit_fixture_payloads()
    runner = {
        "mode": "subprocess-receipts",
        "receipts": [
            {"returncode": 0, "stdout": {"runner_profile": "stxp-codex-builder"}},
            {"returncode": 0, "stdout": {"runner_profile": "stxp-codex-builder"}},
            {"returncode": 0, "stdout": json.dumps({"runner_profile": "stxp-codex-builder"})},
        ],
    }

    audit = audit_completion(
        report=report,
        bootstrap=bootstrap,
        readiness_receipt=readiness,
        runner_receipt=runner,
        scheduler_receipt=scheduler,
        cron_install_receipt=cron_install,
        activation_config=ActivationConfig(
            reviewer_accepted_controlled_pilot=True,
            linear_evidence_reliable=True,
        ),
        phase_evidence_issues=PHASE_ISSUES,
    )

    runner_item = next(item for item in audit.items if item["key"] == "runner_adapters")
    assert runner_item["status"] == "missing"
    assert any("successful_lanes=1" in item for item in runner_item["evidence"])
    assert any("raw_successful_receipts=3" in item for item in runner_item["evidence"])


def test_completion_audit_rejects_unknown_runner_profiles():
    report, bootstrap, readiness, runner, scheduler, cron_install = _audit_fixture_payloads()
    runner = {
        "mode": "subprocess-receipts",
        "receipts": [
            {"returncode": 0, "stdout": {"runner_profile": "foo"}},
            {"returncode": 0, "stdout": {"runner_profile": "bar"}},
            {"returncode": 0, "stdout": json.dumps({"runner_profile": "baz"})},
        ],
    }

    audit = audit_completion(
        report=report,
        bootstrap=bootstrap,
        readiness_receipt=readiness,
        runner_receipt=runner,
        scheduler_receipt=scheduler,
        cron_install_receipt=cron_install,
        activation_config=ActivationConfig(
            reviewer_accepted_controlled_pilot=True,
            linear_evidence_reliable=True,
        ),
        phase_evidence_issues=PHASE_ISSUES,
    )

    runner_item = next(item for item in audit.items if item["key"] == "runner_adapters")
    assert runner_item["status"] == "missing"
    assert any("successful_lanes=0" in item for item in runner_item["evidence"])
    assert any("unknown_profiles=bar,baz,foo" in item for item in runner_item["evidence"])


def test_completion_audit_treats_bootstrap_created_primitives_as_verified():
    from hermes_cli.stxp_completion_audit import _bootstrap_verified

    bootstrap = {
        "plan": {
            "contract": {
                "blocked_state_present": False,
                "blocked_fallback_ready": False,
            },
            "counts": {
                "labels_missing": 2,
                "states_missing": 1,
                "custom_views_missing": 1,
            },
        },
        "applied": {"labels": True, "states": True, "views": True},
        "created": {
            "labels": [{"name": "blocked"}, {"name": "ready:auto-dispatch"}],
            "states": [{"name": "Blocked"}],
            "custom_views": [{"name": "Blocked"}],
        },
    }

    ok, evidence = _bootstrap_verified(bootstrap)

    assert ok is True
    assert "blocked_state_present=True" in evidence
    assert "labels_missing=0" in evidence


def test_completion_audit_requires_full_workflow_contract_states():
    from hermes_cli.stxp_completion_audit import _bootstrap_verified

    bootstrap = {
        "plan": {
            "contract": {
                "blocked_state_present": True,
                "blocked_fallback_ready": True,
                "missing_states": ["In Review"],
            },
            "counts": {
                "labels_missing": 0,
                "states_missing": 0,
                "custom_views_missing": 0,
            },
        }
    }

    ok, evidence = _bootstrap_verified(bootstrap)

    assert ok is False
    assert "contract_missing_states=In Review" in evidence


def test_completion_audit_reports_incomplete_when_phase_evidence_is_missing():
    report, bootstrap, readiness, runner, scheduler, cron_install = _audit_fixture_payloads()

    audit = audit_completion(
        report=report,
        bootstrap=bootstrap,
        readiness_receipt=readiness,
        runner_receipt=runner,
        scheduler_receipt=scheduler,
        cron_install_receipt=cron_install,
        activation_config=ActivationConfig(
            reviewer_accepted_controlled_pilot=True,
            linear_evidence_reliable=True,
        ),
        phase_evidence_issues=("STXP-394",),
    )

    assert audit.outcome == "incomplete"
    phase = next(item for item in audit.items if item["key"] == "phase_evidence")
    assert phase["status"] == "missing"


def test_stxp_completion_audit_cli_renders_json(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    report, bootstrap, readiness, runner, scheduler, cron_install = _audit_fixture_payloads()
    paths = {}
    for name, payload in (
        ("report", report),
        ("bootstrap", bootstrap),
        ("readiness", readiness),
        ("runner", runner),
        ("scheduler", scheduler),
        ("cron_install", cron_install),
    ):
        path = tmp_path / f"{name}.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        paths[name] = path

    from hermes_cli import kanban as kanban_cli

    root = argparse.ArgumentParser()
    subparsers = root.add_subparsers(dest="command")
    kanban_cli.build_parser(subparsers)
    ns = root.parse_args(
        [
            "kanban",
            "stxp-completion-audit",
            "--report-json",
            str(paths["report"]),
            "--bootstrap-json",
            str(paths["bootstrap"]),
            "--readiness-json",
            str(paths["readiness"]),
            "--runner-json",
            str(paths["runner"]),
            "--scheduler-json",
            str(paths["scheduler"]),
            "--cron-install-json",
            str(paths["cron_install"]),
            "--reviewer-accepted-controlled-pilot",
            "--linear-evidence-reliable",
            "--json",
            *[
                arg
                for issue in PHASE_ISSUES
                for arg in ("--phase-evidence-issue", issue)
            ],
        ]
    )

    assert kanban_cli.kanban_command(ns) == 0
    out = json.loads(capsys.readouterr().out)

    assert out["outcome"] == "human_gated"
    assert out["summary"]["missing"] == 0
    assert out["summary"]["verified"] == 11
