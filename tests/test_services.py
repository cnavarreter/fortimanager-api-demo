"""Tests for the FortiManager workflows, run against the built-in mock FortiManager.

These need only pytest (no FastAPI/httpx), so they run anywhere.
"""

import asyncio

import pytest

from app import services as svc
from app.fmg.client import FMGClient, FMGError, start_recording
from app.fmg.mock import MockFMG

ADOM = "root"


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def mock():
    return MockFMG(task_seconds=0)


@pytest.fixture
def client(mock):
    return FMGClient(mock, username="api-admin", password="secret")


def test_login_and_password_redaction(client):
    async def go():
        calls = start_recording()
        status = await svc.system_status(client)
        return status, calls

    status, calls = run(go())
    assert "Version" in status
    assert calls[0]["url"] == "/sys/login/user"
    assert calls[0]["request"]["params"][0]["data"]["passwd"] == "***"
    assert calls[1]["request"]["session"] == "***"


def test_token_auth_sends_bearer_and_no_session(mock):
    seen = {}

    async def transport(body, headers):
        seen["headers"] = headers
        seen["body"] = body
        return await mock(body, headers)

    c = FMGClient(transport, api_key="abc123")
    run(svc.system_status(c))
    assert seen["headers"]["Authorization"] == "Bearer abc123"
    assert "session" not in seen["body"]


def test_device_inventory_normalized(client):
    devices = run(svc.list_devices(client, ADOM))
    hq = next(d for d in devices if d["name"] == "FGT-HQ-01")
    assert hq["firmware"] == "v7.4.5 build2702"
    assert hq["vdoms"] == ["root"]
    assert {d["conn_status"] for d in devices} <= {"up", "down"}


def test_firmware_summary_flags_inconsistent_platform(client):
    summary = run(svc.firmware_summary(client, ADOM))
    fgt60 = next(p for p in summary["platforms"] if p["platform"] == "FortiGate-60F")
    assert not fgt60["consistent"]
    assert fgt60["most_common"] in fgt60["versions"]


def test_write_without_lock_fails_in_workspace_mode(client):
    with pytest.raises(FMGError) as err:
        run(svc.add_policy(client, ADOM, "HQ-Policy", {"name": "x"}, ws=False))
    assert "lock" in str(err.value).lower()


def test_policy_crud_wraps_lock_commit_unlock(client, mock):
    async def go():
        calls = start_recording()
        res = await svc.add_policy(
            client, ADOM, "HQ-Policy",
            {"name": "Allow-DNS", "srcintf": ["internal"], "dstintf": ["wan1"], "srcaddr": ["LAN-Subnet"],
             "dstaddr": ["all"], "service": ["DNS"], "action": "accept", "schedule": ["always"]},
            ws=True,
        )
        return res, [c["url"].rsplit("/", 1)[-1] for c in calls]

    res, steps = run(go())
    assert res == {"policyid": 4}
    assert steps[-4:] == ["lock", "policy", "commit", "unlock"]
    assert not mock.locked

    policies = run(svc.list_policies(client, ADOM, "HQ-Policy"))
    assert [p["policyid"] for p in policies] == [1, 2, 3, 4]

    run(svc.move_policy(client, ADOM, "HQ-Policy", 4, 1, "before", ws=True))
    policies = run(svc.list_policies(client, ADOM, "HQ-Policy"))
    assert [p["policyid"] for p in policies] == [4, 1, 2, 3]

    run(svc.update_policy(client, ADOM, "HQ-Policy", 4, {"status": "disable"}, ws=True))
    run(svc.delete_policy(client, ADOM, "HQ-Policy", 4, ws=True))
    assert len(run(svc.list_policies(client, ADOM, "HQ-Policy"))) == 3


def test_unlock_happens_even_when_change_fails(client, mock):
    with pytest.raises(FMGError):
        run(svc.delete_policy(client, ADOM, "HQ-Policy", 999, ws=True))
    assert not mock.locked


def test_packages_flatten_folders_and_status(client):
    pkgs = run(svc.list_packages(client, ADOM))
    paths = {p["path"] for p in pkgs}
    assert "Branches/Branch-Standard" in paths
    branch = next(p for p in pkgs if p["path"] == "Branches/Branch-Standard")
    assert len(branch["scope"]) == 3
    assert any(s["status"] == "modified" for s in branch["status"])


def test_preview_then_commit_install(client, mock):
    scope = ["FGT-BR-01", "FGT-BR-02"]
    result = run(svc.preview_install(client, ADOM, "Branches/Branch-Standard", scope, interval=0))
    assert result["install_task"] and result["preview_task"]
    assert all("config firewall policy" in p["message"] for p in result["previews"])

    task_id = run(svc.commit_preview(client, ADOM, scope, result["install_task"]))
    task = run(svc.wait_task(client, task_id, interval=0))
    assert task["state"] == "done"
    run(svc.list_tasks(client))  # settles on_done hooks
    assert mock.pkg_status["FGT-BR-02"] == "installed"


def test_install_to_offline_device_reports_error_line(client):
    task_id = run(svc.install_package(client, ADOM, "DC-Policy", ["FGT-DC-01"]))
    task = run(svc.get_task(client, task_id))
    assert task["state"] == "error"
    assert task["lines"][0]["detail"].lower().startswith("device is offline")


def test_script_create_run_and_output(client):
    run(svc.create_script(client, ADOM, {"name": "get-ver", "content": "get system status"}, ws=True))
    names = [s["name"] for s in run(svc.list_scripts(client, ADOM))]
    assert "get-ver" in names
    task_id = run(svc.run_script(client, ADOM, "get-ver", ["FGT-BR-01"]))
    assert run(svc.wait_task(client, task_id, interval=0))["state"] == "done"
    run(svc.list_tasks(client))
    out = run(svc.script_output(client, ADOM, "FGT-BR-01"))
    assert "Serial-Number" in out["content"]


def test_firmware_upgrade_preview_does_not_change_version(client):
    task_id = run(svc.upgrade_firmware(client, ADOM, ["FGT-BR-02"], "7.4-b2795", preview=True))
    assert run(svc.wait_task(client, task_id, interval=0))["state"] == "done"
    dev = next(d for d in run(svc.list_devices(client, ADOM)) if d["name"] == "FGT-BR-02")
    assert dev["firmware"].startswith("v7.2.10")


def test_task_id_extraction():
    assert svc.task_id_from({"task": 12}) == 12
    assert svc.task_id_from({"taskid": [7]}) == 7
    assert svc.task_id_from([{"task": "9"}]) == 9
    assert svc.task_id_from(None) is None


def test_package_stats_counts_policies(client):
    stats = run(svc.package_stats(client, ADOM))
    by_path = {p["path"]: p["policies"] for p in stats["packages"]}
    assert by_path == {"HQ-Policy": 3, "Branches/Branch-Standard": 2, "DC-Policy": 1}
    assert stats["total_packages"] == 3 and stats["total_policies"] == 6


def test_count_shapes_and_numeric_enum_normalization():
    assert svc._count_from(6) == 6
    assert svc._count_from({"count": 4}) == 4
    assert svc._count_from([{"policyid": 1}, {"policyid": 2}]) == 2
    pol = svc.normalize_policy({"action": 1, "status": 0, "nat": 1, "name": "x"})
    assert (pol["action"], pol["status"], pol["nat"]) == ("accept", "disable", "enable")
    assert svc.normalize_policy({"action": "deny"})["action"] == "deny"
