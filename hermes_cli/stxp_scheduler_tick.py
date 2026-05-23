"""Run one bounded STXP scheduler/reporting tick from a dry-run report."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys

from hermes_constants import get_hermes_home
from hermes_cli.stxp_env import load_stxp_dotenvs
from hermes_cli.stxp_evidence import upsert_issue_comment
from hermes_cli.stxp_linear_bootstrap import linear_token
from hermes_cli.stxp_reporting import run_scheduler_tick


DEFAULT_LINEAR_EVIDENCE_ISSUE = "STXP-304"


def default_reports_dir() -> Path:
    return get_hermes_home() / "stxp-execution-os" / "snapshots"


def default_out_dir() -> Path:
    return get_hermes_home() / "stxp-execution-os" / "scheduler"


def resolve_dir(value: str | None, default: Path) -> Path:
    return Path(value).expanduser() if value else default


def _latest_report(reports_dir: Path) -> Path:
    matches = sorted(reports_dir.expanduser().glob("stxp-dispatch-dry-run-*.json"))
    if not matches:
        raise RuntimeError(f"no stxp-dispatch-dry-run-*.json files in {reports_dir}")
    return matches[-1]


def _load_report(path: Path) -> dict:
    try:
        return json.loads(path.expanduser().read_text(encoding="utf-8"))
    except OSError as exc:
        raise RuntimeError(f"could not read report {path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"invalid JSON report {path}: {exc}") from exc


def _linear_evidence_marker(report_path: Path) -> str:
    return f"<!-- linear-ops:scheduler-evidence:{report_path.stem} -->"


def _render_linear_evidence(report: dict, report_path: Path) -> str:
    projects = len(report.get("projects") or [])
    issues = len(report.get("issues") or [])
    queue = len(report.get("queue") or [])
    refused = len(report.get("refused") or [])
    return "\n".join(
        [
            _linear_evidence_marker(report_path),
            "",
            "STXP scheduler evidence committed before Slack mirroring.",
            f"- Report: `{report_path}`",
            f"- Projects: `{projects}`",
            f"- Issues: `{issues}`",
            f"- Queue: `{queue}`",
            f"- Refused/gated: `{refused}`",
            "- Slack rule: delivery is allowed only after this Linear evidence write succeeds.",
        ]
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--report-json")
    source.add_argument("--latest-report", action="store_true")
    parser.add_argument("--reports-dir", default=None)
    parser.add_argument("--out-dir", default=None)
    parser.add_argument("--channel", default="#sitioexpress-agent-ops")
    parser.add_argument("--channel-prefix", default="stxp")
    parser.add_argument("--linear-evidence-committed", action="store_true")
    parser.add_argument("--commit-linear-evidence", action="store_true")
    parser.add_argument("--linear-evidence-issue", default=DEFAULT_LINEAR_EVIDENCE_ISSUE)
    parser.add_argument("--deliver-slack", action="store_true")
    parser.add_argument("--slack-webhook-env", default="STXP_SLACK_WEBHOOK_URL")
    parser.add_argument("--write-receipt", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    reports_dir = resolve_dir(args.reports_dir, default_reports_dir())
    out_dir = resolve_dir(args.out_dir, default_out_dir())
    report_path = Path(args.report_json).expanduser() if args.report_json else _latest_report(reports_dir)
    report = _load_report(report_path)
    if args.deliver_slack or args.commit_linear_evidence:
        load_stxp_dotenvs()
    linear_evidence_committed = args.linear_evidence_committed
    evidence_write = None
    if args.commit_linear_evidence:
        marker = _linear_evidence_marker(report_path)
        body = _render_linear_evidence(report, report_path)
        evidence_write = upsert_issue_comment(linear_token(), args.linear_evidence_issue, marker, body)
        linear_evidence_committed = True
    webhook = os.environ.get(args.slack_webhook_env) if args.deliver_slack else None
    tick = run_scheduler_tick(
        report,
        channel=args.channel,
        channel_prefix=args.channel_prefix,
        linear_evidence_committed=linear_evidence_committed,
        webhook_url=webhook,
    )
    output = {
        "report_path": str(report_path),
        "linear_evidence_committed": linear_evidence_committed,
        "linear_evidence_issue": args.linear_evidence_issue if linear_evidence_committed else None,
        "linear_evidence_write": evidence_write,
        "tick": tick.as_dict(),
    }
    if args.write_receipt:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        out_dir.mkdir(parents=True, exist_ok=True)
        receipt_path = out_dir / f"stxp-scheduler-tick-{stamp}.json"
        receipt_path.write_text(json.dumps(output, indent=2, ensure_ascii=False), encoding="utf-8")
        output["receipt_path"] = str(receipt_path)

    if args.json:
        print(json.dumps(output, indent=2, ensure_ascii=False))
    else:
        print("Actions: " + ", ".join(tick.actions))
        print(f"Report: {report_path}")
        print(f"Review queue: {len(tick.review_queue)}")
        print(f"Slack delivery: {tick.delivery['reason']}")
        if output.get("receipt_path"):
            print(f"Receipt: {output['receipt_path']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
