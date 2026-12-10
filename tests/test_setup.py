"""Tests for the web Setup form logic and the .env writer (no FastAPI needed)."""

import pytest

from app import envfile
from app.config import Settings, env_values, settings_from_form, settings_view, split_host


def base(**kw):
    s = dict(
        fmg_host="", api_key=None, username=None, password=None, verify_ssl=False, timeout=30, default_adom="root",
        read_only=True, mock=True, task_timeout=180, mock_task_seconds=6,
    )
    s.update(kw)
    return Settings(**s)


def test_split_host():
    assert split_host("10.0.0.5:8443") == ("10.0.0.5", 8443)
    assert split_host("https://fmg.lab.local/") == ("fmg.lab.local", 443)
    assert split_host("") == ("", 443)


def test_form_builds_live_session_settings_with_port():
    form = {"host": "10.0.0.5", "port": 8443, "auth": "session", "username": "api", "password": "pw",
            "adom": "lab", "verify_ssl": False, "read_only": True, "mock": False}
    s = settings_from_form(base(), form)
    assert (s.fmg_host, s.mock, s.auth_mode, s.default_adom) == ("10.0.0.5:8443", False, "session", "lab")
    assert env_values(s, form)["FMG_HOST"] == "10.0.0.5:8443"


def test_port_443_is_omitted_and_scheme_stripped():
    s = settings_from_form(base(), {"host": "https://10.0.0.5", "port": 443, "auth": "token", "api_key": "k"})
    assert s.fmg_host == "10.0.0.5" and s.auth_mode == "token"


def test_empty_password_keeps_saved_one_and_view_hides_it():
    current = base(fmg_host="10.0.0.5", username="api", password="secret", mock=False)
    s = settings_from_form(current, {"host": "10.0.0.5", "auth": "session", "username": "api", "password": ""})
    assert s.password == "secret"
    view = settings_view(s)
    assert "secret" not in str(view) and view["has_password"] is True


def test_missing_credentials_rejected_for_live():
    with pytest.raises(ValueError):
        settings_from_form(base(), {"host": "10.0.0.5", "auth": "session", "username": "api", "password": ""})
    with pytest.raises(ValueError):
        settings_from_form(base(), {"host": "10.0.0.5", "auth": "token", "api_key": ""})


def test_empty_host_means_mock():
    assert settings_from_form(base(), {"host": "", "auth": "session"}).mock is True


def test_update_env_keeps_comments_and_quotes_values(tmp_path, monkeypatch):
    monkeypatch.setattr(envfile, "EXAMPLE_PATH", tmp_path / "missing")
    path = tmp_path / ".env"
    path.write_text("# my comment\nFMG_HOST=old\nOTHER=keep\n")
    envfile.update_env({"FMG_HOST": "10.0.0.5:8443", "FMG_PASSWORD": 'p@ss "word" #1'}, path)
    text = path.read_text()
    assert "# my comment" in text and "OTHER=keep" in text and "FMG_HOST=10.0.0.5:8443" in text
    assert 'FMG_PASSWORD="p@ss \\"word\\" #1"' in text
    dotenv = pytest.importorskip("dotenv")
    assert dotenv.dotenv_values(path)["FMG_PASSWORD"] == 'p@ss "word" #1'
