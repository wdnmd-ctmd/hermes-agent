"""Environment loading helpers for direct STXP module entrypoints."""

from __future__ import annotations

import os
from pathlib import Path

from hermes_constants import get_default_hermes_root, get_hermes_home


def _manual_load_env_file(path: Path) -> None:
    if not path.exists():
        return
    lines = path.read_text(encoding="utf-8-sig", errors="replace").splitlines(keepends=True)
    try:
        from hermes_cli.config import _sanitize_env_lines

        lines = _sanitize_env_lines(lines)
    except Exception:
        pass
    for line in lines:
        text = line.strip()
        if not text or text.startswith("#") or "=" not in text:
            continue
        key, _, value = text.partition("=")
        os.environ[key.strip()] = value.strip().strip("\"'")


def _load_home_env(home: Path) -> None:
    try:
        from hermes_cli.env_loader import load_hermes_dotenv
    except ModuleNotFoundError:
        _manual_load_env_file(home / ".env")
        return

    load_hermes_dotenv(hermes_home=home)


def load_stxp_dotenvs() -> None:
    """Load default-root and active-profile `.env` files for direct STXP CLIs."""

    seen: set[Path] = set()
    for home in (get_default_hermes_root(), get_hermes_home()):
        resolved = home.expanduser()
        if resolved in seen:
            continue
        seen.add(resolved)
        _load_home_env(resolved)
