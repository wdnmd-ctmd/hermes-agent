#!/usr/bin/env python3
"""Apply STXP readiness/risk labels from a dispatcher dry-run report."""

from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from hermes_cli.stxp_readiness_apply import main


if __name__ == "__main__":
    raise SystemExit(main())
