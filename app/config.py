"""Application settings, read from environment variables (or a .env file)."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, replace


def _bool(value: str | None, default: bool = False) -> bool:
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    fmg_host: str
    api_key: str | None
    username: str | None
    password: str | None
    verify_ssl: bool
    timeout: float
    default_adom: str
    read_only: bool
    mock: bool
    task_timeout: float
    mock_task_seconds: float
    allow_web_setup: bool = True

    @property
    def auth_mode(self) -> str:
        if self.mock:
            return "mock"
        return "token" if self.api_key else "session"

    @classmethod
    def from_env(cls) -> Settings:
        host = os.getenv("FMG_HOST", "").strip()
        mock = _bool(os.getenv("FMG_MOCK"), default=not host)
        return cls(
            fmg_host=host,
            api_key=os.getenv("FMG_API_KEY") or None,
            username=os.getenv("FMG_USERNAME") or None,
            password=os.getenv("FMG_PASSWORD") or None,
            verify_ssl=_bool(os.getenv("FMG_VERIFY_SSL"), default=False),
            timeout=float(os.getenv("FMG_TIMEOUT", "30")),
            default_adom=os.getenv("FMG_ADOM", "root"),
            read_only=_bool(os.getenv("READ_ONLY"), default=True),
            mock=mock,
            task_timeout=float(os.getenv("TASK_TIMEOUT", "180")),
            mock_task_seconds=float(os.getenv("MOCK_TASK_SECONDS", "6")),
            allow_web_setup=_bool(os.getenv("ALLOW_WEB_SETUP"), default=True),
        )

    def validate(self) -> None:
        if self.mock:
            return
        if not self.fmg_host:
            raise RuntimeError("FMG_HOST is required unless FMG_MOCK=true")
        if not self.api_key and not (self.username and self.password):
            raise RuntimeError("Set FMG_API_KEY, or FMG_USERNAME and FMG_PASSWORD")


# ---------------------------------------------------------- web setup form
def split_host(host: str) -> tuple[str, int]:
    """'10.0.0.5:8443' -> ('10.0.0.5', 8443); default port 443."""
    host = re.sub(r"^https?://", "", host or "").strip().rstrip("/")
    if host.count(":") == 1:
        name, _, port = host.partition(":")
        if port.isdigit():
            return name, int(port)
    return host, 443


def settings_view(s: Settings, env_path: str = ".env", env_exists: bool = False) -> dict:
    """What the Setup page may see. Never includes the password or API key."""
    ip, port = split_host(s.fmg_host)
    return {
        "mode": "mock" if s.mock else "live",
        "host": s.fmg_host,
        "host_ip": ip,
        "port": port,
        "auth": s.auth_mode,
        "username": s.username or "",
        "has_api_key": bool(s.api_key),
        "has_password": bool(s.password),
        "verify_ssl": s.verify_ssl,
        "default_adom": s.default_adom,
        "read_only": s.read_only,
        "allow_web_setup": s.allow_web_setup,
        "env_path": env_path,
        "env_exists": env_exists,
    }


def settings_from_form(current: Settings, form: dict) -> Settings:
    """Build new settings from the Setup form. Empty password/API key keeps the saved one."""
    host, _ = split_host(str(form.get("host", "")))
    port = int(form.get("port") or 443)
    if not 1 <= port <= 65535:
        raise ValueError("Port must be between 1 and 65535.")
    fmg_host = f"{host}:{port}" if host and port != 443 else host
    use_mock = bool(form.get("mock")) or not fmg_host
    auth = form.get("auth", "session")
    if auth not in ("session", "token"):
        raise ValueError("Unknown login method.")
    if auth == "token":
        api_key = (form.get("api_key") or "").strip() or current.api_key
        username, password = current.username, current.password
    else:
        api_key = None
        username = (form.get("username") or "").strip() or None
        password = form.get("password") or current.password
    new = replace(
        current,
        fmg_host=fmg_host,
        api_key=api_key,
        username=username,
        password=password,
        verify_ssl=bool(form.get("verify_ssl")),
        default_adom=(form.get("adom") or "").strip() or "root",
        read_only=bool(form.get("read_only", True)),
        mock=use_mock,
    )
    if not use_mock:
        if auth == "token" and not api_key:
            raise ValueError("Enter the API key.")
        if auth == "session" and not (username and password):
            raise ValueError("Enter the username and password.")
    return new


def env_values(new: Settings, form: dict) -> dict[str, str]:
    """The .env keys written by the Setup form."""
    values = {
        "FMG_HOST": new.fmg_host,
        "FMG_VERIFY_SSL": "true" if new.verify_ssl else "false",
        "FMG_ADOM": new.default_adom,
        "READ_ONLY": "true" if new.read_only else "false",
        "FMG_MOCK": "true" if form.get("mock") else "",
    }
    if form.get("auth") == "token":
        values["FMG_API_KEY"] = new.api_key or ""
    else:
        values.update({"FMG_API_KEY": "", "FMG_USERNAME": new.username or "", "FMG_PASSWORD": new.password or ""})
    return values
