"""Apply STXP readiness/risk labels from a dispatcher dry-run report."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any, Mapping, Optional

from hermes_constants import get_hermes_home
from hermes_cli.stxp_linear_bootstrap import LABELS_QUERY, graphql, linear_token

READINESS_LABELS = {
    "ready:auto-dispatch",
    "ready:needs-human",
    "ready:needs-scrum",
    "ready:needs-project-map",
    "ready:research-first",
    "ready:review-only",
    "dispatch:failed",
}
TERMINAL_STATE_TYPES = {"completed", "canceled", "duplicate"}
TERMINAL_STATE_NAMES = {"done", "completed", "canceled", "cancelled", "duplicate"}


ISSUE_LABELS_QUERY = """
query($id: String!) {
  issue(id: $id) {
    id
    identifier
    labels { nodes { id name } }
  }
}
"""

ISSUE_UPDATE_LABELS = """
mutation($id: String!, $input: IssueUpdateInput!) {
  issueUpdate(id: $id, input: $input) {
    success
    issue {
      id
      identifier
      labels { nodes { id name } }
    }
  }
}
"""


def default_out_dir() -> Path:
    return get_hermes_home() / "stxp-execution-os" / "readiness"


def resolve_out_dir(value: str | None) -> Path:
    return Path(value).expanduser() if value else default_out_dir()


def _state_name(item: Mapping[str, Any]) -> str:
    value = item.get("state") or item.get("status")
    if isinstance(value, Mapping):
        return str(value.get("name") or "").strip()
    return str(value or "").strip()


def _state_type(item: Mapping[str, Any]) -> str:
    value = item.get("state") or item.get("status")
    if isinstance(value, Mapping):
        return str(value.get("type") or "").strip()
    return str(item.get("state_type") or item.get("statusType") or "").strip()


def _terminal_issue(item: Mapping[str, Any]) -> bool:
    return _state_type(item).casefold() in TERMINAL_STATE_TYPES or _state_name(item).casefold() in TERMINAL_STATE_NAMES


@dataclass(frozen=True)
class ReadinessApplyPlan:
    issue_id: str
    required_labels: tuple[str, ...]
    labels_to_add: tuple[str, ...]
    labels_to_remove: tuple[str, ...]
    skipped_labels: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _team_labels(token: str, team_id: str) -> dict[str, str]:
    after = None
    labels: dict[str, str] = {}
    while True:
        data = graphql(token, LABELS_QUERY, {"teamId": team_id, "after": after})["team"]["labels"]
        for item in data["nodes"]:
            labels[item["name"]] = item["id"]
        page = data["pageInfo"]
        if not page["hasNextPage"]:
            return labels
        after = page["endCursor"]


def existing_labels_from_snapshot(snapshot: Mapping[str, Any]) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for item in snapshot.get("issues") or []:
        issue_id = str(item.get("identifier") or item.get("id") or "").strip()
        if not issue_id:
            continue
        labels = set()
        for label in item.get("labels") or []:
            if isinstance(label, Mapping):
                name = str(label.get("name") or "").strip()
            else:
                name = str(label or "").strip()
            if name:
                labels.add(name)
        out[issue_id] = labels
    return out


def build_readiness_apply_plan(
    report: Mapping[str, Any],
    *,
    existing_labels_by_issue: Optional[Mapping[str, set[str]]] = None,
    available_labels: Optional[Mapping[str, str]] = None,
    limit: Optional[int] = None,
) -> list[ReadinessApplyPlan]:
    existing_labels_by_issue = existing_labels_by_issue or {}
    has_available_label_index = available_labels is not None
    available_label_ids = available_labels or {}
    plans: list[ReadinessApplyPlan] = []
    for item in report.get("issues") or []:
        if _terminal_issue(item):
            continue
        issue_id = str(item.get("issue_id") or "").strip()
        if not issue_id:
            continue
        required = [label for label in item.get("required_labels") or [] if str(label).strip()]
        existing = existing_labels_by_issue.get(issue_id, set())
        required_set = set(required)
        to_add = []
        skipped = []
        for label in required:
            if label in existing:
                continue
            if has_available_label_index and label not in available_label_ids:
                skipped.append(label)
                continue
            to_add.append(label)
        to_remove = [
            label
            for label in sorted(existing & READINESS_LABELS)
            if label not in required_set
        ]
        if to_add or to_remove or skipped:
            plans.append(
                ReadinessApplyPlan(
                    issue_id=issue_id,
                    required_labels=tuple(dict.fromkeys(required)),
                    labels_to_add=tuple(dict.fromkeys(to_add)),
                    labels_to_remove=tuple(dict.fromkeys(to_remove)),
                    skipped_labels=tuple(dict.fromkeys(skipped)),
                )
            )
        if limit is not None and len(plans) >= limit:
            break
    return plans


def apply_readiness_labels(
    token: str,
    report: Mapping[str, Any],
    *,
    team_id: str,
    existing_labels_by_issue: Optional[Mapping[str, set[str]]] = None,
    apply: bool = False,
    limit: Optional[int] = None,
) -> dict[str, Any]:
    available = _team_labels(token, team_id)
    existing = dict(existing_labels_by_issue or {})
    all_plans = build_readiness_apply_plan(
        report,
        existing_labels_by_issue=existing,
        available_labels=available,
    )
    plans = all_plans[:limit] if limit is not None else all_plans
    complete_scan = len(plans) == len(all_plans)
    applied: list[dict[str, str]] = []
    already_present: list[dict[str, str]] = []
    removed: list[dict[str, str]] = []
    already_absent: list[dict[str, str]] = []
    unchanged: list[str] = []
    updated: list[str] = []
    if apply:
        for plan in plans:
            if not plan.labels_to_add and not plan.labels_to_remove:
                continue
            issue = graphql(token, ISSUE_LABELS_QUERY, {"id": plan.issue_id})["issue"]
            if not issue:
                raise RuntimeError(f"Linear issue {plan.issue_id!r} not found")
            required = set(plan.required_labels)
            original_label_ids: list[str] = []
            existing_label_ids: list[str] = []
            live_label_names: set[str] = set()
            for label in ((issue.get("labels") or {}).get("nodes") or []):
                label_id = label.get("id")
                label_name = str(label.get("name") or "").strip()
                if not label_id:
                    continue
                original_label_ids.append(str(label_id))
                if label_name:
                    live_label_names.add(label_name)
                if label_name in READINESS_LABELS and label_name not in required:
                    removed.append({"issue_id": plan.issue_id, "label": label_name})
                    continue
                existing_label_ids.append(str(label_id))
            for label in plan.labels_to_remove:
                if label not in live_label_names:
                    already_absent.append({"issue_id": plan.issue_id, "label": label})
            merged_label_ids = list(existing_label_ids)
            for label in plan.labels_to_add:
                label_id = available[label]
                if label_id not in merged_label_ids:
                    merged_label_ids.append(label_id)
                    applied.append({"issue_id": plan.issue_id, "label": label})
                else:
                    already_present.append({"issue_id": plan.issue_id, "label": label})
            if merged_label_ids == original_label_ids:
                unchanged.append(plan.issue_id)
                continue
            result = graphql(
                token,
                ISSUE_UPDATE_LABELS,
                {"id": issue["id"], "input": {"labelIds": merged_label_ids}},
            )["issueUpdate"]
            if result.get("success") is not True or not result.get("issue"):
                raise RuntimeError(f"Linear issue label update failed for {plan.issue_id}")
            updated.append(plan.issue_id)
    return {
        "apply": apply,
        "complete_scan": complete_scan,
        "limit": limit,
        "plans": [plan.as_dict() for plan in plans],
        "applied": applied,
        "already_present": already_present,
        "removed": removed,
        "already_absent": already_absent,
        "updated": updated,
        "unchanged": unchanged,
        "counts": {
            "issues_with_missing_labels": len(plans),
            "all_issues_with_missing_labels": len(all_plans),
            "complete_scan": complete_scan,
            "labels_to_add": sum(len(plan.labels_to_add) for plan in plans),
            "labels_to_remove": sum(len(plan.labels_to_remove) for plan in plans),
            "labels_skipped": sum(len(plan.skipped_labels) for plan in plans),
            "labels_applied": len(applied),
            "labels_already_present": len(already_present),
            "labels_removed": len(removed),
            "labels_already_absent": len(already_absent),
            "issues_updated": len(updated),
            "issues_unchanged": len(unchanged),
        },
    }


def write_receipt(receipt: Mapping[str, Any], out_dir: str | Path) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = Path(out_dir).expanduser()
    path.mkdir(parents=True, exist_ok=True)
    receipt_path = path / f"stxp-readiness-apply-{stamp}.json"
    receipt_path.write_text(json.dumps(receipt, indent=2, ensure_ascii=False), encoding="utf-8")
    return receipt_path


def team_id_from_snapshot(snapshot: Mapping[str, Any]) -> Optional[str]:
    team = snapshot.get("team") or {}
    if not isinstance(team, Mapping):
        return None
    text = str(team.get("id") or "").strip()
    return text or None


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report-json", required=True)
    parser.add_argument("--snapshot-json", default=None)
    parser.add_argument("--team-id", default=None)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--out-dir", default=None)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    report = json.loads(Path(args.report_json).expanduser().read_text(encoding="utf-8"))
    existing = None
    snapshot = None
    if args.snapshot_json:
        snapshot = json.loads(Path(args.snapshot_json).expanduser().read_text(encoding="utf-8"))
        existing = existing_labels_from_snapshot(snapshot)
    team_id = args.team_id or (team_id_from_snapshot(snapshot) if snapshot else None)
    if not team_id:
        raise RuntimeError("missing Linear team id: pass --snapshot-json from stxp_linear_snapshot or --team-id")
    receipt = apply_readiness_labels(
        linear_token(),
        report,
        team_id=team_id,
        existing_labels_by_issue=existing,
        apply=args.apply,
        limit=args.limit,
    )
    receipt["report_json"] = str(Path(args.report_json).expanduser())
    receipt["team_id"] = team_id
    if args.snapshot_json:
        receipt["snapshot_json"] = str(Path(args.snapshot_json).expanduser())
    receipt_path = write_receipt(receipt, resolve_out_dir(args.out_dir))
    receipt["receipt_path"] = str(receipt_path)
    if args.json:
        print(json.dumps(receipt, indent=2, ensure_ascii=False))
    else:
        counts = receipt["counts"]
        print(
            f"readiness apply: {counts['issues_with_missing_labels']} issues, "
            f"{counts['labels_to_add']} labels to add, {counts['labels_applied']} applied"
        )
        print(f"Receipt: {receipt_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
