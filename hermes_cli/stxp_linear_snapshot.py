"""Fetch STXP Linear snapshots and emit a read-only dispatch dry-run report."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import urllib.error
import urllib.request

from hermes_constants import get_hermes_home
from hermes_cli import stxp_dispatch
from hermes_cli.stxp_env import load_stxp_dotenvs


GRAPHQL_URL = "https://api.linear.app/graphql"
TERMINAL_STATE_TYPES = {"completed", "canceled", "duplicate"}


def default_out_dir() -> Path:
    return get_hermes_home() / "stxp-execution-os" / "snapshots"


def resolve_out_dir(value: str | None) -> Path:
    return Path(value).expanduser() if value else default_out_dir()


def _linear_token() -> str:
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


def _graphql(token: str, query: str, variables: dict) -> dict:
    body = json.dumps({"query": query, "variables": variables}).encode("utf-8")
    req = urllib.request.Request(
        GRAPHQL_URL,
        data=body,
        headers={"Authorization": token, "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Linear GraphQL HTTP {exc.code}: {detail}") from exc
    if payload.get("errors"):
        raise RuntimeError(json.dumps(payload["errors"], indent=2))
    return payload["data"]


TEAM_QUERY = """
query($key: String!) {
  teams(filter: { key: { eq: $key } }) {
    nodes { id key name }
  }
}
"""

PROJECTS_QUERY = """
query($teamId: String!, $after: String) {
  team(id: $teamId) {
    projects(first: 50, after: $after, includeArchived: false) {
      nodes {
        id
        name
        description
        content
        url
        createdAt
        updatedAt
        startedAt
        completedAt
        canceledAt
        status { name type }
        initiatives { nodes { name } }
        lead { name }
      }
      pageInfo { hasNextPage endCursor }
    }
  }
}
"""

ISSUES_QUERY = """
query($teamId: String!, $after: String) {
  team(id: $teamId) {
    issues(first: 100, after: $after, includeArchived: false) {
      nodes {
        id
        identifier
        title
        description
        url
        createdAt
        updatedAt
        dueDate
        priority
        state { name type }
        project { name }
        labels { nodes { name } }
      }
      pageInfo { hasNextPage endCursor }
    }
  }
}
"""


def _fetch_team(token: str, key: str) -> dict:
    nodes = _graphql(token, TEAM_QUERY, {"key": key})["teams"]["nodes"]
    if not nodes:
        raise RuntimeError(f"Linear team {key!r} not found")
    return nodes[0]


def _fetch_connection(token: str, query: str, team_id: str, key: str) -> list[dict]:
    after = None
    out: list[dict] = []
    while True:
        data = _graphql(token, query, {"teamId": team_id, "after": after})["team"][key]
        out.extend(data["nodes"])
        page = data["pageInfo"]
        if not page["hasNextPage"]:
            return out
        after = page["endCursor"]


def _normalize_project(project: dict) -> dict:
    project = dict(project)
    project["initiatives"] = project.get("initiatives", {}).get("nodes", [])
    return project


def _normalize_issue(issue: dict) -> dict:
    issue = dict(issue)
    issue["id"] = issue.get("identifier") or issue.get("id")
    issue["status"] = issue.pop("state", None)
    issue["project"] = (issue.get("project") or {}).get("name")
    issue["labels"] = issue.get("labels", {}).get("nodes", [])
    if issue.get("priority") is not None:
        issue["priority"] = {"value": issue["priority"]}
    return issue


def _state_type(issue: dict) -> str:
    status = issue.get("status") or issue.get("state")
    if isinstance(status, dict):
        return str(status.get("type") or "").strip().casefold()
    return str(issue.get("state_type") or issue.get("statusType") or "").strip().casefold()


def _is_terminal_issue(issue: dict) -> bool:
    return _state_type(issue) in TERMINAL_STATE_TYPES


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--team", default="STXP")
    parser.add_argument(
        "--out-dir",
        default=None,
        help="Directory for snapshot/report JSON files",
    )
    parser.add_argument("--json", action="store_true", help="Print machine-readable summary")
    args = parser.parse_args(argv)

    token = _linear_token()
    team = _fetch_team(token, args.team)
    projects = [_normalize_project(item) for item in _fetch_connection(token, PROJECTS_QUERY, team["id"], "projects")]
    fetched_issues = [_normalize_issue(item) for item in _fetch_connection(token, ISSUES_QUERY, team["id"], "issues")]
    terminal_issues = [issue for issue in fetched_issues if _is_terminal_issue(issue)]
    issues = [issue for issue in fetched_issues if not _is_terminal_issue(issue)]
    report = stxp_dispatch.dry_run_dispatch(projects=projects, issues=issues).as_dict()

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_dir = resolve_out_dir(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    snapshot_path = out_dir / f"stxp-linear-snapshot-{stamp}.json"
    report_path = out_dir / f"stxp-dispatch-dry-run-{stamp}.json"

    snapshot = {
        "team": team,
        "projects": projects,
        "issues": issues,
        "terminal_issues_skipped": terminal_issues,
    }
    snapshot_path.write_text(json.dumps(snapshot, indent=2, ensure_ascii=False), encoding="utf-8")
    report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    summary = {
        "team": team,
        "projects": len(projects),
        "issues": len(issues),
        "terminal_issues_skipped": len(terminal_issues),
        "queue": len(report["queue"]),
        "refused": len(report["refused"]),
        "snapshot_path": str(snapshot_path),
        "report_path": str(report_path),
    }
    if args.json:
        print(json.dumps(summary, indent=2, ensure_ascii=False))
    else:
        print(
            f"STXP snapshot: {summary['projects']} projects, {summary['issues']} issues, "
            f"{summary['queue']} queued, {summary['refused']} refused"
        )
        if terminal_issues:
            print(f"Terminal issues skipped: {len(terminal_issues)}")
        print(f"Snapshot: {snapshot_path}")
        print(f"Dry-run:   {report_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
