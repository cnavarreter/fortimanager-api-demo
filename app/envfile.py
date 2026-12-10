"""Read/update the project's .env file from the web Setup page."""

from __future__ import annotations

import os
import re
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parents[1]
ENV_PATH = PROJECT_DIR / ".env"
EXAMPLE_PATH = PROJECT_DIR / ".env.example"

_LINE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=")


def _quote(value: str) -> str:
    if value == "" or re.fullmatch(r"[A-Za-z0-9_.:/@%+,-]+", value):
        return value
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def update_env(values: dict[str, str], path: Path = ENV_PATH) -> Path:
    """Set KEY=value lines in .env, keeping comments and other keys. Creates it from .env.example."""
    if path.exists():
        lines = path.read_text().splitlines()
    elif EXAMPLE_PATH.exists() and path == ENV_PATH:
        lines = EXAMPLE_PATH.read_text().splitlines()
    else:
        lines = []
    pending = dict(values)
    out = []
    for line in lines:
        match = _LINE.match(line)
        if match and match.group(1) in pending:
            key = match.group(1)
            out.append(f"{key}={_quote(pending.pop(key))}")
        else:
            out.append(line)
    for key, value in pending.items():
        out.append(f"{key}={_quote(value)}")
    path.write_text("\n".join(out) + "\n")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    for key, value in values.items():  # keep os.environ in sync for later restarts in this process
        os.environ[key] = value
    return path
