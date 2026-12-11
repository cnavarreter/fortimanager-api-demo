"""FortiManager workflows built on the JSON-RPC client.

Endpoints follow the FortiManager 8.0 JSON API reference on FNDN.
"""

from __future__ import annotations

import asyncio
import time
from collections import Counter
from contextlib import asynccontextmanager
from typing import Any
from collections.abc import AsyncIterator, Iterable

from .fmg.client import FMGClient, FMGError

TERMINAL_TASK_STATES = {"done", "error", "cancelled", "aborted", "warning", "to_continue"}

DEVICE_FIELDS = [
    "name", "hostname", "ip", "sn", "platform_str", "os_type", "os_ver", "mr", "patch", "build",
    "conn_status", "conf_status", "db_status", "dev_status", "ha_mode", "mgmt_mode", "desc",
    "last_checked", "last_resync",
]

POLICY_FIELDS = [
    "policyid", "name", "srcintf", "dstintf", "srcaddr", "dstaddr", "service", "action",
    "schedule", "nat", "logtraffic", "status", "comments", "uuid",
]

TASK_FIELDS = [
    "id", "title", "src", "state", "percent", "tot_percent", "num_lines", "num_done",
    "num_err", "num_warn", "user", "adom", "start_tm", "end_tm",
]

_CONN = {0: "unknown", 1: "up", 2: "down"}
_CONF = {0: "unknown", 1: "insync", 2: "outofsync"}


# ------------------------------------------------------------------ helpers
def as_list(data: Any) -> list:
    if data is None:
        return []
    return data if isinstance(data, list) else [data]


def task_id_from(data: Any) -> int | None:
    """Exec commands return the task ID as {"task": N}, {"taskid": N} or a list."""
    if isinstance(data, list):
        data = data[0] if data else None
    if isinstance(data, dict):
        for key in ("task", "taskid", "tid"):
            if key in data:
                value = data[key]
                if isinstance(value, list):
                    value = value[0] if value else None
                return int(value) if value not in (None, "") else None
    if isinstance(data, (int, str)) and str(data).isdigit():
        return int(data)
    return None


def scope_list(items: Iterable[dict | str]) -> list[dict]:
    """Normalize device targets into FortiManager scope objects: [{"name", "vdom"}]."""
    scope = []
    for item in items:
        if isinstance(item, str):
            name, _, vdom = item.partition("/")
            scope.append({"name": name, "vdom": vdom or "root"})
        else:
            scope.append({"name": item["name"], "vdom": item.get("vdom") or "root"})
    return scope


def firmware_string(dev: dict) -> str:
    major = str(dev.get("os_ver", "")).split(".")[0]
    if not major or major == "unknown":
        return "unknown"
    build = dev.get("build")
    build_txt = f" build{int(build):04d}" if str(build or "").isdigit() else ""
    return f"v{major}.{dev.get('mr', 0)}.{dev.get('patch', 0)}{build_txt}"


def _sym(value: Any, table: dict) -> Any:
    return table.get(value, value) if isinstance(value, int) else value


# ------------------------------------------------------------------ system
async def system_status(c: FMGClient) -> dict:
    return await c.get("/sys/status") or {}


async def list_adoms(c: FMGClient) -> list[dict]:
    data = await c.get("/dvmdb/adom", fields=["name", "desc", "os_ver", "mr", "state"])
    return [{"name": a.get("name"), "desc": a.get("desc", "")} for a in as_list(data)]


async def workspace_mode(c: FMGClient) -> str:
    """Return "disabled", "normal" (workspace) or "workflow"."""
    try:
        data = await c.get("/cli/global/system/global", fields=["workspace-mode"])
    except FMGError:
        return "unknown"
    value = (data or {}).get("workspace-mode", "disabled")
    return {0: "disabled", 1: "normal", 2: "workflow"}.get(value, value) if isinstance(value, int) else str(value)


async def lock_info(c: FMGClient, adom: str) -> list:
    return as_list(await c.get(f"/dvmdb/adom/{adom}/workspace/lockinfo"))


@asynccontextmanager
async def adom_lock(c: FMGClient, adom: str, enabled: bool) -> AsyncIterator[None]:
    """Lock -> (changes) -> commit -> unlock, required when workspace mode is on."""
    if not enabled:
        yield
        return
    base = f"/dvmdb/adom/{adom}/workspace"
    await c.exec(f"{base}/lock")
    try:
        yield
        await c.exec(f"{base}/commit")
    finally:
        try:
            await c.exec(f"{base}/unlock")
        except FMGError:
            pass


# ------------------------------------------------------------------ devices
async def list_devices(c: FMGClient, adom: str) -> list[dict]:
    data = await c.get(f"/dvmdb/adom/{adom}/device", fields=DEVICE_FIELDS, loadsub=1)
    devices = []
    for d in as_list(data):
        vdoms = [v.get("name") for v in as_list(d.get("vdom")) if v.get("name")] or ["root"]
        devices.append(
            {
                **{k: d.get(k) for k in DEVICE_FIELDS},
                "conn_status": _sym(d.get("conn_status"), _CONN),
                "conf_status": _sym(d.get("conf_status"), _CONF),
                "firmware": firmware_string(d),
                "vdoms": vdoms,
            }
        )
    return devices


async def refresh_device(c: FMGClient, adom: str, device: str) -> int | None:
    data = await c.exec(
        "/dvm/cmd/update/device",
        {"adom": adom, "device": device, "flags": ["create_task", "nonblocking"]},
    )
    return task_id_from(data)


# ----------------------------------------------------------------- firmware
async def firmware_summary(c: FMGClient, adom: str) -> dict:
    devices = await list_devices(c, adom)
    by_platform: dict[str, Counter] = {}
    for d in devices:
        by_platform.setdefault(d.get("platform_str") or "unknown", Counter())[d["firmware"]] += 1
    platforms = []
    for platform, counts in sorted(by_platform.items()):
        most_common = counts.most_common(1)[0][0]
        platforms.append(
            {"platform": platform, "versions": dict(counts), "most_common": most_common, "consistent": len(counts) == 1}
        )
    versions = Counter(d["firmware"] for d in devices)
    return {"devices": devices, "platforms": platforms, "versions": dict(versions)}


async def upgrade_firmware(
    c: FMGClient, adom: str, devices: list, image: str, preview: bool = True, schedule_time: str | None = None
) -> int | None:
    data: dict[str, Any] = {"adom": adom, "device": scope_list(devices), "image": image, "create_task": "enable"}
    if preview:
        data["flags"] = "f_preview"
    if schedule_time:
        data["schedule_time"] = schedule_time
    return task_id_from(await c.exec("/um/image/upgrade/ext", data))


# ----------------------------------------------------------------- packages
def _flatten_packages(items: list, prefix: str = "") -> list[dict]:
    out = []
    for item in items:
        name = item.get("name", "")
        if item.get("type") == "folder":
            out.extend(_flatten_packages(as_list(item.get("subobj")), f"{prefix}{name}/"))
        else:
            scope = as_list(item.get("scope member"))
            out.append(
                {
                    "name": name,
                    "path": f"{prefix}{name}",
                    "folder": prefix.rstrip("/"),
                    "oid": item.get("oid"),
                    "scope": [{"name": s.get("name"), "vdom": s.get("vdom") or "root"} for s in scope],
                }
            )
    return out


async def list_packages(c: FMGClient, adom: str) -> list[dict]:
    packages = _flatten_packages(as_list(await c.get(f"/pm/pkg/adom/{adom}")))
    try:
        status = as_list(await c.get(f"/pm/config/adom/{adom}/_package/status"))
    except FMGError:
        status = []
    for pkg in packages:
        pkg["status"] = [
            {"device": s.get("dev"), "vdom": s.get("vdom"), "status": s.get("status")}
            for s in status
            if s.get("pkg") in (pkg["path"], pkg["name"])
        ]
    return packages


async def create_package(c: FMGClient, adom: str, name: str, scope: list, ws: bool) -> Any:
    data: dict[str, Any] = {"name": name, "type": "pkg"}
    if scope:
        data["scope member"] = scope_list(scope)
    async with adom_lock(c, adom, ws):
        return await c.add(f"/pm/pkg/adom/{adom}", data)


async def set_package_scope(c: FMGClient, adom: str, pkg: str, scope: list, ws: bool) -> Any:
    async with adom_lock(c, adom, ws):
        return await c.update(f"/pm/pkg/adom/{adom}/{pkg}", {"scope member": scope_list(scope)})


async def delete_package(c: FMGClient, adom: str, pkg: str, ws: bool) -> Any:
    async with adom_lock(c, adom, ws):
        return await c.delete(f"/pm/pkg/adom/{adom}/{pkg}")


# ----------------------------------------------------------------- policies
def _policy_url(adom: str, pkg: str, policyid: int | str | None = None) -> str:
    url = f"/pm/config/adom/{adom}/pkg/{pkg}/firewall/policy"
    return f"{url}/{policyid}" if policyid is not None else url


# Some FortiManager builds return these enums as numbers even with verbose=1.
_POLICY_ENUMS = {
    "action": {0: "deny", 1: "accept", 2: "ipsec"},
    "status": {0: "disable", 1: "enable"},
    "nat": {0: "disable", 1: "enable"},
}


def normalize_policy(policy: dict) -> dict:
    out = dict(policy)
    for field, mapping in _POLICY_ENUMS.items():
        value = out.get(field)
        if isinstance(value, int) and not isinstance(value, bool):
            out[field] = mapping.get(value, value)
    return out


async def list_policies(c: FMGClient, adom: str, pkg: str) -> list[dict]:
    return [normalize_policy(p) for p in as_list(await c.get(_policy_url(adom, pkg), fields=POLICY_FIELDS))]


def _count_from(data: Any) -> int:
    """option=count returns a number; accept the shapes different builds use."""
    if isinstance(data, bool):
        return int(data)
    if isinstance(data, int):
        return data
    if isinstance(data, str) and data.isdigit():
        return int(data)
    if isinstance(data, dict):
        for key in ("count", "total", "num"):
            if key in data:
                return _count_from(data[key])
    if isinstance(data, list):
        if len(data) == 1 and not isinstance(data[0], dict):
            return _count_from(data[0])
        return len(data)
    return 0


async def count_policies(c: FMGClient, adom: str, pkg: str) -> int:
    return _count_from(await c.get(_policy_url(adom, pkg), option="count"))


async def package_stats(c: FMGClient, adom: str) -> dict:
    """Total packages, policies per package and total policies in the ADOM."""
    packages = await list_packages(c, adom)
    counts = await asyncio.gather(*(count_policies(c, adom, p["path"]) for p in packages), return_exceptions=True)
    rows = []
    for pkg, count in zip(packages, counts, strict=True):
        failed = isinstance(count, Exception)
        rows.append({
            "path": pkg["path"],
            "name": pkg["name"],
            "folder": pkg["folder"],
            "devices": len(pkg["scope"]),
            "policies": None if failed else count,
            "error": str(count) if failed else None,
        })
    return {
        "total_packages": len(rows),
        "total_policies": sum(r["policies"] or 0 for r in rows),
        "packages": rows,
    }


async def add_policy(c: FMGClient, adom: str, pkg: str, policy: dict, ws: bool) -> Any:
    async with adom_lock(c, adom, ws):
        return await c.add(_policy_url(adom, pkg), policy)


async def update_policy(c: FMGClient, adom: str, pkg: str, policyid: int, changes: dict, ws: bool) -> Any:
    async with adom_lock(c, adom, ws):
        return await c.update(_policy_url(adom, pkg, policyid), changes)


async def delete_policy(c: FMGClient, adom: str, pkg: str, policyid: int, ws: bool) -> Any:
    async with adom_lock(c, adom, ws):
        return await c.delete(_policy_url(adom, pkg, policyid))


async def move_policy(c: FMGClient, adom: str, pkg: str, policyid: int, target: int, option: str, ws: bool) -> Any:
    if option not in ("before", "after"):
        raise ValueError("option must be 'before' or 'after'")
    async with adom_lock(c, adom, ws):
        return await c.move(_policy_url(adom, pkg, policyid), target=target, option=option)


async def policy_objects(c: FMGClient, adom: str) -> dict:
    """Names to offer in the 'add policy' form."""

    async def names(url: str) -> list[str]:
        try:
            return [o.get("name") for o in as_list(await c.get(url, fields=["name"])) if o.get("name")]
        except FMGError:
            return []

    base = f"/pm/config/adom/{adom}/obj"
    addresses, addrgrps, services, svcgrps, interfaces = await asyncio.gather(
        names(f"{base}/firewall/address"),
        names(f"{base}/firewall/addrgrp"),
        names(f"{base}/firewall/service/custom"),
        names(f"{base}/firewall/service/group"),
        names(f"{base}/dynamic/interface"),
    )
    return {
        "addresses": sorted(set(addresses + addrgrps)),
        "services": sorted(set(services + svcgrps)),
        "interfaces": sorted(set(interfaces + ["any"])),
    }


# ------------------------------------------------------------------ install
async def install_package(c: FMGClient, adom: str, pkg: str, scope: list, preview: bool = False) -> int | None:
    data = {
        "adom": adom,
        "pkg": pkg,
        "scope": scope_list(scope),
        "flags": ["preview"] if preview else ["none"],
    }
    return task_id_from(await c.exec("/securityconsole/install/package", data))


async def preview_install(
    c: FMGClient, adom: str, pkg: str, scope: list, timeout: float = 180, interval: float = 2
) -> dict:
    """Three-step install preview.

    1. install/package with the "preview" flag (builds a preview cache, nothing is pushed)
    2. install/preview for the devices (generates the CLI preview)
    3. preview/result for each device (returns the CLI that would be installed)

    Afterwards call commit_preview() to install from the cache, or cancel_preview().
    """
    scope_objs = scope_list(scope)
    install_task = await install_package(c, adom, pkg, scope_objs, preview=True)
    install_state = await wait_task(c, install_task, timeout, interval) if install_task else None

    data = {"adom": adom, "scope": scope_objs, "flags": ["none"]}
    if install_task:
        data["preview_taskid"] = install_task
    preview_task = task_id_from(await c.exec("/securityconsole/install/preview", data))
    if preview_task:
        await wait_task(c, preview_task, timeout, interval)

    previews = []
    for target in scope_objs:
        req: dict[str, Any] = {"adom": adom, "scope": [target]}
        if preview_task:
            req["preview_taskid"] = preview_task
        try:
            result = await c.exec("/securityconsole/preview/result", req)
        except FMGError:
            # Fall back to "last install task" behaviour described in the reference.
            req.pop("preview_taskid", None)
            result = await c.exec("/securityconsole/preview/result", req)
        message = result.get("message") if isinstance(result, dict) else result
        previews.append({"device": target["name"], "vdom": target["vdom"], "message": message or ""})

    return {
        "install_task": install_task,
        "install_task_state": (install_state or {}).get("state"),
        "preview_task": preview_task,
        "previews": previews,
    }


async def commit_preview(c: FMGClient, adom: str, scope: list, install_task: int | None) -> int | None:
    data: dict[str, Any] = {"adom": adom, "scope": scope_list(scope)}
    if install_task:
        data["preview_taskid"] = install_task
    return task_id_from(await c.exec("/securityconsole/package/commit", data))


async def cancel_preview(c: FMGClient, adom: str, install_task: int | None) -> Any:
    data: dict[str, Any] = {"adom": adom}
    if install_task:
        data["preview_taskid"] = install_task
    return await c.exec("/securityconsole/package/cancel/install", data)


# ------------------------------------------------------------------ scripts
def _script_url(adom: str, name: str | None = None) -> str:
    url = f"/pm/config/adom/{adom}/obj/fmg/script"
    return f"{url}/{name}" if name else url


async def list_scripts(c: FMGClient, adom: str) -> list[dict]:
    data = await c.get(_script_url(adom), fields=["name", "type", "target", "desc", "content"])
    return as_list(data)


async def create_script(c: FMGClient, adom: str, script: dict, ws: bool) -> Any:
    data = {
        "name": script["name"],
        "desc": script.get("desc", ""),
        "type": script.get("type", "cli"),
        "target": script.get("target", "remote"),
        "content": script["content"],
    }
    async with adom_lock(c, adom, ws):
        return await c.add(_script_url(adom), data)


async def delete_script(c: FMGClient, adom: str, name: str, ws: bool) -> Any:
    async with adom_lock(c, adom, ws):
        return await c.delete(_script_url(adom, name))


async def run_script(c: FMGClient, adom: str, name: str, scope: list) -> int | None:
    data = {"adom": adom, "script": name, "scope": scope_list(scope)}
    return task_id_from(await c.exec(f"/dvmdb/adom/{adom}/script/execute", data))


async def script_output(c: FMGClient, adom: str, device: str) -> dict:
    data = await c.get(f"/dvmdb/adom/{adom}/script/log/latest/device/{device}")
    if isinstance(data, list):
        data = data[0] if data else {}
    return data or {}


# -------------------------------------------------------------------- tasks
async def list_tasks(c: FMGClient, limit: int = 50) -> list[dict]:
    data = await c.get("/task/task", fields=TASK_FIELDS, sortings=[{"id": -1}], range=[0, limit])
    return as_list(data)


async def get_task(c: FMGClient, task_id: int) -> dict:
    task = await c.get(f"/task/task/{task_id}") or {}
    if isinstance(task, list):
        task = task[0] if task else {}
    task = dict(task)
    task.pop("line", None)
    task["lines"] = as_list(await c.get(f"/task/task/{task_id}/line"))
    return task


async def wait_task(c: FMGClient, task_id: int, timeout: float = 180, interval: float = 2) -> dict:
    deadline = time.monotonic() + timeout
    while True:
        task = await c.get(f"/task/task/{task_id}") or {}
        if isinstance(task, list):
            task = task[0] if task else {}
        state = task.get("state")
        if state in TERMINAL_TASK_STATES or (task.get("percent") == 100 and state != "running"):
            return task
        if time.monotonic() > deadline:
            raise FMGError(f"Timed out waiting for task {task_id}", url=f"/task/task/{task_id}")
        await asyncio.sleep(interval)
