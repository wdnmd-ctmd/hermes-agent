"""Linear bootstrap helpers for the STXP execution OS.

The dry-run dispatcher is intentionally side-effect free.  This module is the
bounded counterpart that can create the Linear primitives the dispatcher needs:
labels, the Blocked workflow state, and simple shared custom views.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
from typing import Any, Iterable, Mapping
import urllib.error
import urllib.request

from hermes_constants import get_hermes_home
from hermes_cli.stxp_env import load_stxp_dotenvs
from hermes_cli import stxp_execution_os as stxp


GRAPHQL_URL = "https://api.linear.app/graphql"

BLOCKED_STATE_PAYLOAD = {
    "name": "Blocked",
    "type": "started",
    "color": "#EB5757",
    "description": "Blocked work requiring explicit unblock action before dispatch or review.",
    "position": 2.5,
}

BOOTSTRAPPABLE_VIEW_FILTERS: dict[str, dict[str, Any]] = {
    "Agent Dispatch Queue": {
        "state": {"name": {"eq": "Todo"}},
        "labels": {"some": {"name": {"eq": "ready:auto-dispatch"}}},
    },
    "Blocked": {
        "or": [
            {"state": {"name": {"eq": "Blocked"}}},
            {
                "labels": {
                    "some": {
                        "name": {
                            "in": [
                                "blocked",
                                "blocked-on-human",
                                "blocked-on-client",
                                "waiting-on-client",
                            ]
                        }
                    }
                }
            },
        ]
    },
    "Needs Diego": {
        "labels": {
            "some": {
                "name": {
                    "in": [
                        "blocked-on-human",
                        "needs-review",
                        "ready:needs-human",
                        "review:human-required",
                    ]
                }
            }
        }
    },
    "Review Queue": {"state": {"name": {"eq": "In Review"}}},
    "Transcript-derived Intake": {
        "state": {"name": {"in": ["Backlog", "Todo"]}},
        "labels": {"some": {"name": {"eq": "transcript-derived"}}},
    },
}


TEAM_QUERY = """
query($key: String!) {
  teams(filter: { key: { eq: $key } }) {
    nodes {
      id
      key
      name
      states(first: 50) { nodes { id name type color description position } }
    }
  }
}
"""

LABELS_QUERY = """
query($teamId: String!, $after: String) {
  team(id: $teamId) {
    labels(first: 100, after: $after) {
      nodes { id name color description }
      pageInfo { hasNextPage endCursor }
    }
  }
}
"""

CUSTOM_VIEWS_QUERY = """
query($after: String) {
  customViews(first: 100, after: $after) {
    nodes {
      id
      name
      description
      color
      filterData
      shared
      team { key name }
    }
    pageInfo { hasNextPage endCursor }
  }
}
"""

ISSUE_LABEL_CREATE = """
mutation($input: IssueLabelCreateInput!) {
  issueLabelCreate(input: $input) {
    success
    issueLabel { id name color description }
  }
}
"""

WORKFLOW_STATE_CREATE = """
mutation($input: WorkflowStateCreateInput!) {
  workflowStateCreate(input: $input) {
    success
    workflowState { id name type color description position }
  }
}
"""

CUSTOM_VIEW_CREATE = """
mutation($input: CustomViewCreateInput!) {
  customViewCreate(input: $input) {
    success
    customView { id name description color filterData shared team { key name } }
  }
}
"""


def linear_token() -> str:
    load_stxp_dotenvs()
    token = os.environ.get("LINEAR_API_KEY") or os.environ.get("LINEAR_TOKEN")
    if token:
        return token
    if platform.system() != "Darwin" or not shutil.which("security"):
        raise RuntimeError("missing Linear token: set LINEAR_API_KEY or add keychain item linear-api-key")
    proc = subprocess.run(
        ["security", "find-generic-password", "-a", os.environ.get("USER", ""), "-s", "linear-api-key", "-w"],
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    token = proc.stdout.strip()
    if not token:
        raise RuntimeError("missing Linear token: set LINEAR_API_KEY or add keychain item linear-api-key")
    return token


def graphql(token: str, query: str, variables: Mapping[str, Any] | None = None) -> dict[str, Any]:
    body = json.dumps({"query": query, "variables": dict(variables or {})}).encode("utf-8")
    request = urllib.request.Request(
        GRAPHQL_URL,
        data=body,
        headers={"Authorization": token, "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Linear GraphQL HTTP {exc.code}: {detail}") from exc
    if payload.get("errors"):
        raise RuntimeError(json.dumps(payload["errors"], indent=2, ensure_ascii=False))
    return payload["data"]


def _fetch_connection(token: str, query: str, key: str) -> list[dict[str, Any]]:
    after = None
    nodes: list[dict[str, Any]] = []
    while True:
        data = graphql(token, query, {"after": after})[key]
        nodes.extend(data["nodes"])
        page = data["pageInfo"]
        if not page["hasNextPage"]:
            return nodes
        after = page["endCursor"]


def _fetch_team_labels(token: str, team_id: str) -> list[dict[str, Any]]:
    after = None
    labels: list[dict[str, Any]] = []
    while True:
        data = graphql(token, LABELS_QUERY, {"teamId": team_id, "after": after})["team"]["labels"]
        labels.extend(data["nodes"])
        page = data["pageInfo"]
        if not page["hasNextPage"]:
            return labels
        after = page["endCursor"]


def fetch_linear_bootstrap_snapshot(token: str, *, team_key: str = stxp.TEAM_KEY) -> dict[str, Any]:
    teams = graphql(token, TEAM_QUERY, {"key": team_key})["teams"]["nodes"]
    if not teams:
        raise RuntimeError(f"Linear team {team_key!r} not found")
    team = teams[0]
    team["labels"] = {"nodes": _fetch_team_labels(token, team["id"])}
    custom_views = [
        item
        for item in _fetch_connection(token, CUSTOM_VIEWS_QUERY, "customViews")
        if (item.get("team") or {}).get("key") == team_key
    ]
    return {"team": team, "custom_views": custom_views}


def _names(items: Iterable[Mapping[str, Any]]) -> set[str]:
    return {str(item.get("name") or "").strip() for item in items if str(item.get("name") or "").strip()}


def build_bootstrap_plan(snapshot: Mapping[str, Any]) -> dict[str, Any]:
    team = snapshot["team"]
    labels = list((team.get("labels") or {}).get("nodes") or [])
    states = list((team.get("states") or {}).get("nodes") or [])
    custom_views = list(snapshot.get("custom_views") or [])
    label_names = _names(labels)
    state_names = _names(states)
    custom_view_names = _names(custom_views)

    missing_labels = [
        payload
        for payload in stxp.required_label_payloads()
        if payload["name"] not in label_names
    ]
    missing_states = []
    if BLOCKED_STATE_PAYLOAD["name"] not in state_names:
        missing_states.append(dict(BLOCKED_STATE_PAYLOAD))

    missing_views = []
    unsupported_views = []
    for view in stxp.GLOBAL_VIEWS:
        payload = {
            "name": view.name,
            "description": view.purpose,
            "color": "#EB5757" if view.name == "Blocked" else "#6366F1",
            "shared": True,
        }
        if view.name in custom_view_names:
            continue
        filter_data = BOOTSTRAPPABLE_VIEW_FILTERS.get(view.name)
        if filter_data:
            missing_views.append({**payload, "filterData": filter_data})
        else:
            unsupported_views.append(
                {
                    **payload,
                    "filter_hint": view.filter_hint,
                    "reason": "dynamic or UI-only filter needs a follow-up view updater",
                }
            )

    contract = stxp.evaluate_workspace_contract(
        workflow_states=state_names,
        labels=label_names,
    )
    existing_views = sorted(custom_view_names)
    return {
        "team": {"id": team["id"], "key": team["key"], "name": team["name"]},
        "contract": contract,
        "existing": {
            "labels": sorted(label_names),
            "states": sorted(state_names),
            "custom_views": existing_views,
        },
        "missing": {
            "labels": missing_labels,
            "states": missing_states,
            "custom_views": missing_views,
            "custom_views_manual": unsupported_views,
        },
        "counts": {
            "labels_existing": len(label_names),
            "labels_missing": len(missing_labels),
            "states_existing": len(state_names),
            "states_missing": len(missing_states),
            "custom_views_existing": len(existing_views),
            "custom_views_missing": len(missing_views),
            "custom_views_manual": len(unsupported_views),
        },
    }


def apply_bootstrap(
    token: str,
    plan: Mapping[str, Any],
    *,
    apply_labels: bool = False,
    apply_states: bool = False,
    apply_views: bool = False,
) -> dict[str, Any]:
    team_id = plan["team"]["id"]
    created = {"labels": [], "states": [], "custom_views": []}

    if apply_labels:
        for payload in plan["missing"]["labels"]:
            data = {k: payload[k] for k in ("name", "description", "color") if payload.get(k) is not None}
            data["teamId"] = team_id
            result = graphql(token, ISSUE_LABEL_CREATE, {"input": data})["issueLabelCreate"]
            if result.get("success") is not True or not result.get("issueLabel"):
                raise RuntimeError(f"Linear label create failed for {payload.get('name')}")
            created["labels"].append(result["issueLabel"])

    if apply_states:
        for payload in plan["missing"]["states"]:
            data = dict(payload)
            data["teamId"] = team_id
            result = graphql(token, WORKFLOW_STATE_CREATE, {"input": data})["workflowStateCreate"]
            if result.get("success") is not True or not result.get("workflowState"):
                raise RuntimeError(f"Linear workflow state create failed for {payload.get('name')}")
            created["states"].append(result["workflowState"])

    if apply_views:
        for payload in plan["missing"]["custom_views"]:
            data = dict(payload)
            data["teamId"] = team_id
            result = graphql(token, CUSTOM_VIEW_CREATE, {"input": data})["customViewCreate"]
            if result.get("success") is not True or not result.get("customView"):
                raise RuntimeError(f"Linear custom view create failed for {payload.get('name')}")
            created["custom_views"].append(result["customView"])

    return created


def default_out_dir() -> Path:
    return get_hermes_home() / "stxp-execution-os" / "bootstrap"


def resolve_out_dir(value: str | None) -> Path:
    return Path(value).expanduser() if value else default_out_dir()


def write_receipt(receipt: Mapping[str, Any], out_dir: str | os.PathLike[str]) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = Path(out_dir).expanduser()
    path.mkdir(parents=True, exist_ok=True)
    receipt_path = path / f"stxp-linear-bootstrap-{stamp}.json"
    receipt_path.write_text(json.dumps(receipt, indent=2, ensure_ascii=False), encoding="utf-8")
    return receipt_path


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--team", default=stxp.TEAM_KEY)
    parser.add_argument("--apply-labels", action="store_true")
    parser.add_argument("--apply-states", action="store_true")
    parser.add_argument("--apply-views", action="store_true")
    parser.add_argument("--apply", action="store_true", help="Apply labels, states, and supported views")
    parser.add_argument(
        "--out-dir",
        default=None,
        help="Directory for bootstrap receipts",
    )
    parser.add_argument("--json", action="store_true", help="Print machine-readable receipt")
    args = parser.parse_args(argv)

    token = linear_token()
    snapshot = fetch_linear_bootstrap_snapshot(token, team_key=args.team)
    plan = build_bootstrap_plan(snapshot)
    applied_flags = {
        "labels": bool(args.apply or args.apply_labels),
        "states": bool(args.apply or args.apply_states),
        "views": bool(args.apply or args.apply_views),
    }
    created = apply_bootstrap(
        token,
        plan,
        apply_labels=applied_flags["labels"],
        apply_states=applied_flags["states"],
        apply_views=applied_flags["views"],
    )
    pre_apply_plan = plan
    if any(applied_flags.values()):
        snapshot = fetch_linear_bootstrap_snapshot(token, team_key=args.team)
        plan = build_bootstrap_plan(snapshot)
    receipt = {
        "team": plan["team"],
        "applied": applied_flags,
        "plan": plan,
        "created": created,
    }
    if any(applied_flags.values()):
        receipt["pre_apply_plan"] = pre_apply_plan
    receipt_path = write_receipt(receipt, resolve_out_dir(args.out_dir))
    receipt["receipt_path"] = str(receipt_path)

    if args.json:
        print(json.dumps(receipt, indent=2, ensure_ascii=False))
    else:
        counts = pre_apply_plan["counts"] if any(applied_flags.values()) else plan["counts"]
        print(
            "STXP Linear bootstrap: "
            f"{counts['labels_missing']} labels, "
            f"{counts['states_missing']} states, "
            f"{counts['custom_views_missing']} views missing before apply"
        )
        print(
            "Created: "
            f"{len(created['labels'])} labels, "
            f"{len(created['states'])} states, "
            f"{len(created['custom_views'])} views"
        )
        print(f"Receipt: {receipt_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
