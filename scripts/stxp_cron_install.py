#!/usr/bin/env python3
"""Plan or apply the safe Hermes cron bridge for the STXP execution OS."""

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
from hermes_cli.stxp_cron_install import (
    apply_cron_install_plan,
    build_cron_install_plan,
)


def default_out_dir() -> Path:
    return get_hermes_home() / "stxp-execution-os" / "cron-install"


def _load_json(path: str | None) -> dict | None:
    if not path:
        return None
    try:
        return json.loads(Path(path).expanduser().read_text(encoding="utf-8"))
    except OSError as exc:
        raise RuntimeError(f"could not read {path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"invalid JSON in {path}: {exc}") from exc


def _current_jobs() -> list[dict]:
    from cron.jobs import list_jobs

    return list_jobs(include_disabled=True)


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
    parser.add_argument("--scripts-dir", default=None)
    parser.add_argument("--apply-scripts", action="store_true")
    parser.add_argument("--apply-cron", action="store_true")
    parser.add_argument("--out-dir", default=None)
    parser.add_argument("--write-receipt", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    plan = build_cron_install_plan(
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
        current_jobs=_current_jobs(),
        scripts_dir=Path(args.scripts_dir) if args.scripts_dir else None,
    )
    output: dict = {"plan": plan.as_dict()}
    if args.apply_scripts or args.apply_cron:
        output["apply"] = apply_cron_install_plan(
            plan,
            apply_scripts=args.apply_scripts,
            apply_cron=args.apply_cron,
        ).as_dict()

    if args.write_receipt:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        out_dir = Path(args.out_dir).expanduser() if args.out_dir else default_out_dir()
        out_dir.mkdir(parents=True, exist_ok=True)
        receipt_path = out_dir / f"stxp-cron-install-{stamp}.json"
        receipt_path.write_text(json.dumps(output, indent=2, ensure_ascii=False), encoding="utf-8")
        output["receipt_path"] = str(receipt_path)

    if args.json:
        print(json.dumps(output, indent=2, ensure_ascii=False))
    else:
        print(f"Activation phase: {plan.activation_phase}")
        print(f"Cron apply allowed: {str(plan.apply_cron_allowed).lower()}")
        print("Actions: " + ", ".join(f"{key}={value}" for key, value in sorted(plan.counts.items())))
        if output.get("apply"):
            apply = output["apply"]
            print("Refused: " + "; ".join(apply["refused"]) if apply["refused"] else "Refused: none")
            print(f"Scripts written: {len(apply['scripts_written'])}")
            print(f"Jobs created: {len(apply['jobs_created'])}")
        if output.get("receipt_path"):
            print(f"Receipt: {output['receipt_path']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
