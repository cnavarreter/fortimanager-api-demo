"""End-to-end tests of the FastAPI routes in mock mode (skipped if FastAPI isn't installed)."""

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402


@pytest.fixture
def make_client(monkeypatch):
    def _make(read_only: bool):
        monkeypatch.setenv("FMG_MOCK", "true")
        monkeypatch.setenv("FMG_HOST", "")
        monkeypatch.setenv("READ_ONLY", "true" if read_only else "false")
        monkeypatch.setenv("MOCK_TASK_SECONDS", "0")
        from app.main import app

        return TestClient(app)

    return _make


def test_meta_and_frontend(make_client):
    with make_client(read_only=True) as client:
        meta = client.get("/api/meta").json()
        assert meta["data"]["mode"] == "mock"
        assert meta["data"]["workspace_mode"] == "normal"
        assert meta["api_calls"], "API calls should be returned for the console"
        assert client.get("/").status_code == 200
        assert client.get("/static/app.js").status_code == 200


def test_read_only_blocks_writes(make_client):
    with make_client(read_only=True) as client:
        res = client.post("/api/policies?pkg=HQ-Policy", json={"name": "x"})
        assert res.status_code == 403
        res = client.post("/api/raw", json={"method": "exec", "url": "/securityconsole/install/package"})
        assert res.status_code == 403
        assert client.post("/api/raw", json={"method": "get", "url": "/sys/status"}).status_code == 200


def test_policy_flow_and_install(make_client):
    with make_client(read_only=False) as client:
        res = client.post("/api/policies?pkg=HQ-Policy", json={"name": "Allow-DNS", "service": ["DNS"]})
        assert res.status_code == 200, res.text
        urls = [c["url"] for c in res.json()["api_calls"]]
        assert urls[0].endswith("/workspace/lock") and urls[-1].endswith("/workspace/unlock")

        preview = client.post(
            "/api/install/preview", json={"pkg": "HQ-Policy", "scope": [{"name": "FGT-HQ-01"}]}
        ).json()["data"]
        assert "Allow-DNS" in preview["previews"][0]["message"]

        commit = client.post(
            "/api/install/commit",
            json={"scope": [{"name": "FGT-HQ-01"}], "install_task": preview["install_task"]},
        ).json()["data"]
        task = client.get(f"/api/tasks/{commit['task_id']}").json()["data"]
        assert task["state"] == "done"


def test_fmg_errors_are_returned_as_502(make_client):
    with make_client(read_only=False) as client:
        res = client.delete("/api/policies/999?pkg=HQ-Policy")
        assert res.status_code == 502
        assert "error" in res.json()


def test_config_endpoint_hides_secrets(make_client, monkeypatch):
    monkeypatch.setenv("FMG_PASSWORD", "supersecret")
    with make_client(read_only=True) as client:
        cfg = client.get("/api/config").json()["data"]
        assert cfg["mode"] == "mock" and cfg["read_only"] is True
        assert "supersecret" not in str(cfg)


def test_setup_test_and_save_switches_connection(make_client, monkeypatch, tmp_path):
    import app.main as main

    written = {}
    monkeypatch.setattr(main, "update_env", lambda values: written.update(values))
    with make_client(read_only=True) as client:
        form = {"host": "", "port": 443, "auth": "session", "adom": "root", "read_only": False, "mock": True}
        test = client.post("/api/config/test", json=form)
        assert test.status_code == 200 and "Version" in test.json()["data"]["status"]

        bad = client.post("/api/config/test", json={**form, "mock": False, "host": "10.0.0.5", "username": "x"})
        assert bad.status_code == 400

        saved = client.post("/api/config", json=form).json()["data"]
        assert saved["read_only"] is False and written["READ_ONLY"] == "false"
        assert client.get("/api/config").json()["data"]["read_only"] is False
