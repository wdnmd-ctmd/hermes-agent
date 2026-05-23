#!/usr/bin/env python3
"""Write a completion audit receipt for the STXP global execution OS."""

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
from hermes_cli.stxp_activation import ActivationConfig
from hermes_cli.stxp_completion_audit import audit_completion


def default_out_dir() -> Path:
    return get_hermes_home() / "stxp-execution-os" / "audits"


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
    parser.add_argument("--report-json", required=True)
    parser.add_argument("--bootstrap-json", required=True)
    parser.add_argument("--readiness-json", required=True)
    parser.add_argument("--runner-json", required=True)
    parser.add_argument("--scheduler-json", required=True)
    parser.add_argument("--cron-install-json", required=True)
    parser.add_argument("--phase-evidence-issue", action="append", default=[])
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
    parser.add_argument("--out-dir", default=None)
    parser.add_argument("--write-receipt", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    audit = audit_completion(
        report=_load_json(args.report_json),
        bootstrap=_load_json(args.bootstrap_json),
        readiness_receipt=_load_json(args.readiness_json),
        runner_receipt=_load_json(args.runner_json),
        scheduler_receipt=_load_json(args.scheduler_json),
        cron_install_receipt=_load_json(args.cron_install_json),
        activation_config=ActivationConfig(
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
        phase_evidence_issues=args.phase_evidence_issue,
    )
    output = audit.as_dict()
    if args.write_receipt:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        out_dir = Path(args.out_dir).expanduser() if args.out_dir else default_out_dir()
        out_dir.mkdir(parents=True, exist_ok=True)
        receipt_path = out_dir / f"stxp-completion-audit-{stamp}.json"
        receipt_path.write_text(json.dumps(output, indent=2, ensure_ascii=False), encoding="utf-8")
        output["receipt_path"] = str(receipt_path)

    if args.json:
        print(json.dumps(output, indent=2, ensure_ascii=False))
    else:
        print(f"Outcome: {audit.outcome}")
        print(
            "Summary: "
            + ", ".join(f"{key}={value}" for key, value in sorted(audit.summary.items()))
        )
        if output.get("receipt_path"):
            print(f"Receipt: {output['receipt_path']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
