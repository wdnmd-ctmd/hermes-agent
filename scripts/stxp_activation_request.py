#!/usr/bin/env python3
"""Render or write the human approval packet for STXP global activation."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from hermes_constants import get_hermes_home
from hermes_cli.stxp_activation import (
    ActivationConfig,
    build_activation_request,
    render_activation_request_markdown,
)


def default_out_dir() -> Path:
    return get_hermes_home() / "stxp-execution-os" / "activation-requests"


def _load_json(path: str | None) -> dict | None:
    if not path:
        return None
    try:
        return json.loads(Path(path).expanduser().read_text(encoding="utf-8"))
    except OSError as exc:
        raise RuntimeError(f"could not read {path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"invalid JSON in {path}: {exc}") from exc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report-json", default=None)
    parser.add_argument("--human-approved", action="store_true")
    parser.add_argument("--reviewer-accepted-controlled-pilot", action="store_true")
    parser.add_argument("--linear-evidence-reliable", action="store_true")
    parser.add_argument("--global-dispatch-enabled", action="store_true")
    parser.add_argument("--allow-live-dispatch", action="store_true")
    parser.add_argument("--cron-enabled", action="store_true")
    parser.add_argument("--slack-webhook-configured", action="store_true")
    parser.add_argument("--linear-only-reporting-approved", action="store_true")
    parser.add_argument("--max-concurrent-workers", type=int, default=0)
    parser.add_argument("--daily-budget-usd", type=float, default=None)
    parser.add_argument("--master-issue", default="STXP-304")
    parser.add_argument("--blocker-issue", default="STXP-415")
    parser.add_argument("--out-dir", default=None)
    parser.add_argument("--write-receipt", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    request = build_activation_request(
        ActivationConfig(
            human_approved=args.human_approved,
            reviewer_accepted_controlled_pilot=args.reviewer_accepted_controlled_pilot,
            linear_evidence_reliable=args.linear_evidence_reliable,
            global_dispatch_enabled=args.global_dispatch_enabled,
            dry_run_only=not args.allow_live_dispatch,
            cron_enabled=args.cron_enabled,
            slack_webhook_configured=args.slack_webhook_configured,
            linear_only_reporting_approved=args.linear_only_reporting_approved,
            max_concurrent_workers=args.max_concurrent_workers,
            daily_budget_usd=args.daily_budget_usd,
        ),
        report=_load_json(args.report_json),
        master_issue=args.master_issue,
        blocker_issue=args.blocker_issue,
    )
    output = request.as_dict()
    markdown = render_activation_request_markdown(request)

    if args.write_receipt:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        out_dir = Path(args.out_dir).expanduser() if args.out_dir else default_out_dir()
        out_dir.mkdir(parents=True, exist_ok=True)
        json_path = out_dir / f"stxp-activation-request-{stamp}.json"
        md_path = out_dir / f"stxp-activation-request-{stamp}.md"
        json_path.write_text(json.dumps(output, indent=2, ensure_ascii=False), encoding="utf-8")
        md_path.write_text(markdown, encoding="utf-8")
        output["receipt_path"] = str(json_path)
        output["markdown_path"] = str(md_path)

    if args.json:
        print(json.dumps(output, indent=2, ensure_ascii=False))
    else:
        print(markdown, end="")
        if args.write_receipt:
            print(f"\nReceipt: {output['receipt_path']}")
            print(f"Markdown: {output['markdown_path']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
