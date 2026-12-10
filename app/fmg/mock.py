"""In-memory FortiManager simulator.

Answers the same JSON-RPC URLs the app uses, with realistic-looking data, so the
UI can be demoed (and tested in CI) without a real FortiManager. Tasks progress
over MOCK_TASK_SECONDS; workspace mode is enabled so lock/commit/unlock is shown.
"""

from __future__ import annotations

import asyncio
import copy
import itertools
import re
import time
from typing import Any
from collections.abc import Callable


class _MockError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _dev(name, hostname, ip, sn, platform, ver, mr, patch, build, conn="up", ha="standalone"):
    return {
        "name": name, "hostname": hostname, "ip": ip, "sn": sn, "platform_str": platform,
        "os_type": "fos", "os_ver": ver, "mr": mr, "patch": patch, "build": build,
        "conn_status": conn, "conf_status": "insync", "db_status": "nomod", "dev_status": "installed",
        "ha_mode": ha, "mgmt_mode": "fmg", "desc": "", "last_checked": int(time.time()) - 600,
        "last_resync": int(time.time()) - 3600, "vdom": [{"name": "root"}],
    }


def _pol(pid, name, src, dst, saddr, daddr, svc, action="accept", nat="disable", comments=""):
    return {
        "policyid": pid, "name": name, "srcintf": [src], "dstintf": [dst], "srcaddr": [saddr],
        "dstaddr": [daddr], "service": [svc], "action": action, "schedule": ["always"], "nat": nat,
        "logtraffic": "all", "status": "enable", "comments": comments, "uuid": f"0000-mock-{pid:04d}",
    }


class MockFMG:
    def __init__(self, task_seconds: float = 6.0):
        self.task_seconds = task_seconds
        self._task_ids = itertools.count(4101)
        self._oids = itertools.count(3001)
        self._log_ids = itertools.count(501)
        self.tasks: dict[int, dict] = {}
        self.locked = False
        self.dirty = False
        self.workspace_mode = "normal"
        self.previews: dict[int, dict] = {}

        self.devices = {
            d["name"]: d
            for d in [
                _dev("FGT-HQ-01", "hq-fw01", "10.10.0.1", "FG200FTK2190001", "FortiGate-200F", "7.0", 4, 5, 2702, ha="AP"),
                _dev("FGT-BR-01", "branch01", "10.20.0.1", "FGT60FTK2190011", "FortiGate-60F", "7.0", 4, 5, 2702),
                _dev("FGT-BR-02", "branch02", "10.20.1.1", "FGT60FTK2190012", "FortiGate-60F", "7.0", 2, 10, 1706),
                _dev("FGT-BR-03", "branch03", "10.20.2.1", "FGT40FTK2190013", "FortiGate-40F", "7.0", 4, 4, 2662),
                _dev("FGT-DC-01", "dc-fw01", "10.30.0.1", "FG600FTK2190021", "FortiGate-600F", "7.0", 4, 5, 2702, conn="down"),
            ]
        }

        self.packages: dict[str, dict] = {
            "HQ-Policy": {
                "name": "HQ-Policy", "folder": "", "oid": next(self._oids),
                "scope": [{"name": "FGT-HQ-01", "vdom": "root"}],
                "policies": [
                    _pol(1, "LAN-to-Internet", "internal", "wan1", "LAN-Subnet", "all", "ALL", nat="enable"),
                    _pol(2, "LAN-to-DMZ-Web", "internal", "dmz", "LAN-Subnet", "Web-Servers", "HTTPS"),
                    _pol(3, "Block-Bad-Hosts", "any", "any", "Blocked-Hosts", "all", "ALL", action="deny"),
                ],
            },
            "Branches/Branch-Standard": {
                "name": "Branch-Standard", "folder": "Branches", "oid": next(self._oids),
                "scope": [{"name": n, "vdom": "root"} for n in ("FGT-BR-01", "FGT-BR-02", "FGT-BR-03")],
                "policies": [
                    _pol(1, "Branch-LAN-Internet", "lan", "wan", "Branch-LAN", "all", "ALL", nat="enable"),
                    _pol(2, "Branch-to-HQ-Apps", "lan", "hq-vpn", "Branch-LAN", "HQ-Apps", "HTTPS"),
                ],
            },
            "DC-Policy": {
                "name": "DC-Policy", "folder": "", "oid": next(self._oids),
                "scope": [{"name": "FGT-DC-01", "vdom": "root"}],
                "policies": [_pol(1, "DC-Mgmt", "mgmt", "servers", "Admin-Hosts", "all", "SSH")],
            },
        }
        self.pkg_status: dict[str, str] = {
            "FGT-HQ-01": "installed", "FGT-BR-01": "installed", "FGT-BR-02": "modified",
            "FGT-BR-03": "installed", "FGT-DC-01": "installed",
        }
        self.devices["FGT-BR-02"]["conf_status"] = "outofsync"

        self.objects = {
            "firewall/address": ["all", "LAN-Subnet", "Branch-LAN", "Web-Servers", "HQ-Apps", "Blocked-Hosts", "Admin-Hosts"],
            "firewall/addrgrp": ["Internal-Nets"],
            "firewall/service/custom": ["ALL", "HTTP", "HTTPS", "SSH", "DNS", "PING"],
            "firewall/service/group": ["Web Access"],
            "dynamic/interface": ["internal", "wan1", "dmz", "lan", "wan", "hq-vpn", "mgmt", "servers"],
        }

        self.scripts: dict[str, dict] = {
            "show-system-status": {
                "name": "show-system-status", "type": "cli", "target": "remote",
                "desc": "Read-only: collect system status", "content": "get system status",
            },
            "set-ntp-server": {
                "name": "set-ntp-server", "type": "cli", "target": "remote", "desc": "Configure NTP",
                "content": "config system ntp\n    set type custom\n    config ntpserver\n        edit 1\n            set server \"pool.ntp.org\"\n        next\n    end\nend",
            },
        }
        self.script_logs: dict[str, dict] = {}

        self._routes: list[tuple[str, re.Pattern, Callable]] = [
            ("exec", r"^/sys/login/user$", self._login),
            ("exec", r"^/sys/logout$", lambda m, p: None),
            ("get", r"^/sys/status$", self._sys_status),
            ("get", r"^/dvmdb/adom$", lambda m, p: [{"name": "root", "desc": "Default ADOM", "os_ver": "7.0", "mr": 4}]),
            ("get", r"^/cli/global/system/global$", lambda m, p: {"workspace-mode": self.workspace_mode}),
            ("get", r"^/dvmdb/adom/[^/]+/workspace/lockinfo$", self._lockinfo),
            ("exec", r"^/dvmdb/adom/[^/]+/workspace/lock$", self._lock),
            ("exec", r"^/dvmdb/adom/[^/]+/workspace/commit$", self._commit),
            ("exec", r"^/dvmdb/adom/[^/]+/workspace/unlock$", self._unlock),
            ("get", r"^/dvmdb/adom/[^/]+/device$", lambda m, p: copy.deepcopy(list(self.devices.values()))),
            ("exec", r"^/dvm/cmd/update/device$", self._refresh_device),
            ("exec", r"^/um/image/upgrade/ext$", self._upgrade),
            ("get", r"^/pm/pkg/adom/[^/]+$", self._pkg_tree),
            ("add", r"^/pm/pkg/adom/[^/]+$", self._pkg_add),
            ("update", r"^/pm/pkg/adom/[^/]+/(.+)$", self._pkg_update),
            ("delete", r"^/pm/pkg/adom/[^/]+/(.+)$", self._pkg_delete),
            ("get", r"^/pm/config/adom/[^/]+/_package/status$", self._pkg_status),
            ("get", r"^/pm/config/adom/[^/]+/pkg/(.+)/firewall/policy$", self._policies),
            ("add", r"^/pm/config/adom/[^/]+/pkg/(.+)/firewall/policy$", self._policy_add),
            ("update", r"^/pm/config/adom/[^/]+/pkg/(.+)/firewall/policy/(\d+)$", self._policy_update),
            ("delete", r"^/pm/config/adom/[^/]+/pkg/(.+)/firewall/policy/(\d+)$", self._policy_delete),
            ("move", r"^/pm/config/adom/[^/]+/pkg/(.+)/firewall/policy/(\d+)$", self._policy_move),
            ("get", r"^/pm/config/adom/[^/]+/obj/(firewall/address|firewall/addrgrp|firewall/service/custom|firewall/service/group|dynamic/interface)$", self._objects),
            ("exec", r"^/securityconsole/install/package$", self._install_package),
            ("exec", r"^/securityconsole/install/preview$", self._install_preview),
            ("exec", r"^/securityconsole/preview/result$", self._preview_result),
            ("exec", r"^/securityconsole/package/commit$", self._commit_preview),
            ("exec", r"^/securityconsole/package/cancel/install$", lambda m, p: None),
            ("get", r"^/pm/config/adom/[^/]+/obj/fmg/script$", lambda m, p: copy.deepcopy(list(self.scripts.values()))),
            ("add", r"^/pm/config/adom/[^/]+/obj/fmg/script$", self._script_add),
            ("delete", r"^/pm/config/adom/[^/]+/obj/fmg/script/(.+)$", self._script_delete),
            ("exec", r"^/dvmdb/adom/[^/]+/script/execute$", self._script_run),
            ("get", r"^/dvmdb/adom/[^/]+/script/log/latest/device/(.+)$", self._script_log),
            ("get", r"^/task/task$", self._task_list),
            ("get", r"^/task/task/(\d+)$", lambda m, p: self._task_view(int(m.group(1)))),
            ("get", r"^/task/task/(\d+)/line$", lambda m, p: self._task_view(int(m.group(1)))["line"]),
        ]
        self._routes = [(meth, re.compile(rx), fn) for meth, rx, fn in self._routes]

    # ---------------------------------------------------------------- entry
    async def __call__(self, body: dict, headers: dict) -> dict:
        await asyncio.sleep(0)
        method = body.get("method")
        params = (body.get("params") or [{}])[0]
        url = params.get("url", "")
        out: dict[str, Any] = {"id": body.get("id")}
        result: dict[str, Any] = {"url": url}
        try:
            self._settle_tasks()
            data = self._dispatch(method, url, params)
            result["status"] = {"code": 0, "message": "OK"}
            if data is not None:
                result["data"] = data
            if url == "/sys/login/user":
                out["session"] = "mock-session-0123456789"
        except _MockError as err:
            result["status"] = {"code": err.code, "message": err.message}
        out["result"] = [result]
        return out

    def _dispatch(self, method: str, url: str, params: dict) -> Any:
        for meth, rx, fn in self._routes:
            if meth == method:
                match = rx.match(url)
                if match:
                    data = fn(match, params)
                    if method == "get" and isinstance(data, list):
                        data = self._apply_get_options(data, params)
                    return data
        raise _MockError(-6, "Invalid url")

    @staticmethod
    def _apply_get_options(items: list, params: dict) -> Any:
        """Simple support for filter (==, !=, like, in), fields and option=count."""
        flt = params.get("filter")
        if flt and len(flt) >= 3 and isinstance(flt[0], str):
            field, op, value = flt[0], flt[1], flt[2:] if flt[1] == "in" else flt[2]

            def ok(item):
                v = str(item.get(field, ""))
                if op == "==":
                    return v == str(value)
                if op == "!=":
                    return v != str(value)
                if op == "like":
                    return re.fullmatch(re.escape(str(value)).replace("%", ".*"), v, re.I) is not None
                if op == "in":
                    return v in [str(x) for x in value]
                return True

            items = [i for i in items if ok(i)]
        if params.get("option") == "count":
            return len(items)
        fields = params.get("fields")
        if fields and all(isinstance(i, dict) for i in items):
            keep = set(fields) | {"vdom", "scope member", "subobj", "type"}
            items = [{k: v for k, v in i.items() if k in keep} for i in items]
        return items

    # -------------------------------------------------------------- helpers
    def _require_lock(self):
        if self.workspace_mode != "disabled" and not self.locked:
            raise _MockError(-20055, "Workspace mode is enabled: lock the ADOM before making changes")
        self.dirty = True

    def _pkg(self, path: str) -> dict:
        if path not in self.packages:
            raise _MockError(-3, "Object does not exist")
        return self.packages[path]

    def _new_task(self, title: str, src: str, targets: list[dict], on_done: Callable | None = None,
                  fail_offline: bool = True) -> int:
        tid = next(self._task_ids)
        self.tasks[tid] = {
            "id": tid, "title": title, "src": src, "user": "api-admin", "adom": 3,
            "created": time.time(), "targets": targets, "on_done": on_done, "settled": False,
            "fail_offline": fail_offline,
        }
        return tid

    def _task_view(self, tid: int) -> dict:
        if tid not in self.tasks:
            raise _MockError(-3, "Object does not exist")
        t = self.tasks[tid]
        elapsed = time.time() - t["created"]
        frac = 1.0 if self.task_seconds <= 0 else min(1.0, elapsed / self.task_seconds)
        done = frac >= 1.0
        lines, errors = [], 0
        for i, target in enumerate(t["targets"]):
            dev = self.devices.get(target["name"], {})
            offline = t["fail_offline"] and dev.get("conn_status") == "down"
            if done and offline:
                state, detail, err = "error", "Device is offline (connection down)", 1
                errors += 1
            elif done:
                state, detail, err = "done", target.get("detail", "Completed successfully"), 0
            else:
                state, detail, err = ("running" if frac > 0 else "pending"), "In progress", 0
            lines.append({
                "oid": i + 1, "name": target["name"], "vdom": target.get("vdom", "root"),
                "ip": dev.get("ip", ""), "state": state, "percent": int(frac * 100), "detail": detail,
                "err": err, "start_tm": int(t["created"]),
                "end_tm": int(t["created"] + self.task_seconds) if done else 0,
            })
        n = len(lines)
        if not done:
            state = "running" if frac > 0 else "pending"
        elif errors == 0:
            state = "done"
        else:
            state = "error" if errors == n else "warning"
        return {
            "id": tid, "title": t["title"], "src": t["src"], "user": t["user"], "adom": t["adom"],
            "state": state, "percent": int(frac * 100), "tot_percent": int(frac * 100),
            "num_lines": n, "num_done": n - errors if done else 0, "num_err": errors, "num_warn": 0,
            "start_tm": int(t["created"]), "end_tm": int(t["created"] + self.task_seconds) if done else 0,
            "line": lines,
        }

    def _settle_tasks(self):
        now = time.time()
        for t in self.tasks.values():
            if not t["settled"] and now - t["created"] >= self.task_seconds:
                t["settled"] = True
                if t["on_done"]:
                    ok = [x for x in t["targets"]
                          if not (t["fail_offline"] and self.devices.get(x["name"], {}).get("conn_status") == "down")]
                    t["on_done"](ok)

    # ----------------------------------------------------------------- system
    def _login(self, m, p):
        data = p.get("data") or {}
        if not data.get("user"):
            raise _MockError(-22, "Login fail")
        return None

    def _sys_status(self, m, p):
        return {
            "Hostname": "FMG-LAB (mock)", "Version": "v8.0.3-build0000 (mock)", "Serial Number": "FMG-VM0000000001",
            "Platform Type": "FMG-VM64", "Admin Domain Configuration": "Enabled", "HA Mode": "Stand Alone",
            "Current Time": time.strftime("%a %b %d %H:%M:%S %Y"),
        }

    def _lockinfo(self, m, p):
        return [{"lock_user": "api-admin", "lock_time": int(time.time()), "dirty": int(self.dirty)}] if self.locked else []

    def _lock(self, m, p):
        if self.locked:
            raise _MockError(-20034, "Workspace is already locked")
        self.locked = True

    def _commit(self, m, p):
        if not self.locked:
            raise _MockError(-20033, "Workspace is not locked")
        self.dirty = False

    def _unlock(self, m, p):
        self.locked = False

    # ---------------------------------------------------------------- devices
    def _refresh_device(self, m, p):
        name = (p.get("data") or {}).get("device")
        if isinstance(name, list):
            name = name[0]
        if name not in self.devices:
            raise _MockError(-3, "Device not found")

        def done(ok):
            for t in ok:
                self.devices[t["name"]]["last_checked"] = int(time.time())

        return {"taskid": self._new_task(f"Refresh device {name}", "device manager", [{"name": name, "vdom": "root"}], done)}

    def _upgrade(self, m, p):
        data = p.get("data") or {}
        targets = copy.deepcopy(data.get("device") or [])
        image = str(data.get("image", ""))
        match = re.match(r"^(\d+)\.(\d+)(?:\.(\d+))?-b(\d+)$", image)
        if not match:
            raise _MockError(-10, "Invalid image format, expected e.g. 7.4-b2795 or 7.4.7-b2795")
        preview = data.get("flags") == "f_preview"
        major, mr, patch, build = match.groups()

        def done(ok):
            if preview:
                return
            for t in ok:
                dev = self.devices[t["name"]]
                dev.update({"os_ver": f"{major}.0", "mr": int(mr), "build": int(build)})
                if patch:
                    dev["patch"] = int(patch)

        title = f"{'Preview ' if preview else ''}firmware upgrade to {image}"
        for t in targets:
            t["detail"] = "Preview: image compatible, upgrade path OK" if preview else f"Upgraded to {image}"
        return {"taskid": self._new_task(title, "fwm", targets, done)}

    # --------------------------------------------------------------- packages
    def _pkg_tree(self, m, p):
        root: list[dict] = []
        folders: dict[str, dict] = {}
        for _path, pkg in self.packages.items():
            node = {"name": pkg["name"], "type": "pkg", "oid": pkg["oid"], "obj ver": 1,
                    "scope member": copy.deepcopy(pkg["scope"])}
            if pkg["folder"]:
                if pkg["folder"] not in folders:
                    folders[pkg["folder"]] = {"name": pkg["folder"], "type": "folder", "oid": next(self._oids), "subobj": []}
                    root.append(folders[pkg["folder"]])
                folders[pkg["folder"]]["subobj"].append(node)
            else:
                root.append(node)
        return root

    def _pkg_add(self, m, p):
        self._require_lock()
        data = p.get("data") or {}
        name = data.get("name")
        if not name:
            raise _MockError(-10, "name is required")
        if name in self.packages:
            raise _MockError(-2, "Object already exists")
        self.packages[name] = {"name": name, "folder": "", "oid": next(self._oids),
                               "scope": data.get("scope member") or [], "policies": []}
        for s in self.packages[name]["scope"]:
            self.pkg_status[s["name"]] = "never installed"
        return {"name": name}

    def _pkg_update(self, m, p):
        self._require_lock()
        pkg = self._pkg(m.group(1))
        data = p.get("data") or {}
        if "scope member" in data:
            pkg["scope"] = data["scope member"]
        return {"name": pkg["name"]}

    def _pkg_delete(self, m, p):
        self._require_lock()
        self._pkg(m.group(1))
        del self.packages[m.group(1)]

    def _pkg_status(self, m, p):
        out = []
        for path, pkg in self.packages.items():
            for s in pkg["scope"]:
                out.append({"dev": s["name"], "vdom": s.get("vdom", "root"), "pkg": path,
                            "status": self.pkg_status.get(s["name"], "never installed")})
        return out

    # --------------------------------------------------------------- policies
    def _mark_modified(self, pkg):
        for s in pkg["scope"]:
            self.pkg_status[s["name"]] = "modified"

    def _policies(self, m, p):
        return copy.deepcopy(self._pkg(m.group(1))["policies"])

    def _policy_add(self, m, p):
        self._require_lock()
        pkg = self._pkg(m.group(1))
        data = dict(p.get("data") or {})
        new_id = max([x["policyid"] for x in pkg["policies"]] or [0]) + 1
        policy = _pol(new_id, data.get("name", f"policy-{new_id}"), "any", "any", "all", "all", "ALL")
        for k, v in data.items():
            if k != "policyid":
                policy[k] = v
        pkg["policies"].append(policy)
        self._mark_modified(pkg)
        return {"policyid": new_id}

    def _find_policy(self, pkg, pid: int) -> int:
        for i, pol in enumerate(pkg["policies"]):
            if pol["policyid"] == pid:
                return i
        raise _MockError(-3, "Object does not exist")

    def _policy_update(self, m, p):
        self._require_lock()
        pkg = self._pkg(m.group(1))
        idx = self._find_policy(pkg, int(m.group(2)))
        pkg["policies"][idx].update({k: v for k, v in (p.get("data") or {}).items() if k != "policyid"})
        self._mark_modified(pkg)
        return {"policyid": int(m.group(2))}

    def _policy_delete(self, m, p):
        self._require_lock()
        pkg = self._pkg(m.group(1))
        pkg["policies"].pop(self._find_policy(pkg, int(m.group(2))))
        self._mark_modified(pkg)

    def _policy_move(self, m, p):
        self._require_lock()
        pkg = self._pkg(m.group(1))
        policy = pkg["policies"].pop(self._find_policy(pkg, int(m.group(2))))
        target = self._find_policy(pkg, int(p.get("target")))
        pkg["policies"].insert(target if p.get("option") == "before" else target + 1, policy)
        self._mark_modified(pkg)

    def _objects(self, m, p):
        return [{"name": n} for n in self.objects[m.group(1)]]

    # ---------------------------------------------------------------- install
    def _pkg_targets(self, data):
        return [{"name": s["name"], "vdom": s.get("vdom", "root")} for s in (data.get("scope") or [])]

    def _install_package(self, m, p):
        data = p.get("data") or {}
        path = data.get("pkg")
        if isinstance(path, list):
            path = path[0]
        pkg = self._pkg(path)
        targets = self._pkg_targets(data) or copy.deepcopy(pkg["scope"])
        preview = "preview" in (data.get("flags") or [])

        def done(ok):
            if preview:
                return
            for t in ok:
                self.pkg_status[t["name"]] = "installed"
                self.devices[t["name"]]["conf_status"] = "insync"

        for t in targets:
            t["detail"] = "Preview cache ready" if preview else "Install and save finished status=OK"
        tid = self._new_task(f"{'Preview ' if preview else ''}install {path}", "security console", targets, done)
        if preview:
            self.previews[tid] = {"pkg": path}
        return {"task": tid}

    def _render_cli(self, pkg) -> str:
        lines = ["config firewall policy"]
        for pol in pkg["policies"]:
            lines.append(f"    edit {pol['policyid']}")
            lines.append(f"        set name \"{pol['name']}\"")
            lines.append(f"        set uuid {pol['uuid']}")
            for field in ("srcintf", "dstintf", "srcaddr", "dstaddr", "service", "schedule"):
                vals = " ".join(f'"{v}"' for v in (pol.get(field) or []))
                lines.append(f"        set {field} {vals}")
            lines.append(f"        set action {pol['action']}")
            if pol.get("status") == "disable":
                lines.append("        set status disable")
            if pol.get("nat") == "enable":
                lines.append("        set nat enable")
            lines.append(f"        set logtraffic {pol.get('logtraffic', 'utm')}")
            lines.append("    next")
        lines.append("end")
        return "\n".join(lines)

    def _install_preview(self, m, p):
        data = p.get("data") or {}
        source = data.get("preview_taskid")
        if isinstance(source, list):
            source = source[0]
        if source not in self.previews:
            raise _MockError(-3, "No preview cache found for this task")
        tid = self._new_task("Generate install preview", "security console", self._pkg_targets(data), fail_offline=False)
        self.previews[tid] = self.previews[source]
        return {"task": tid}

    def _preview_result(self, m, p):
        data = p.get("data") or {}
        source = data.get("preview_taskid")
        if isinstance(source, list):
            source = source[0]
        entry = self.previews.get(source) or (list(self.previews.values())[-1] if self.previews else None)
        if not entry:
            raise _MockError(-3, "No preview available")
        target = (data.get("scope") or [{}])[0].get("name")
        if self.devices.get(target, {}).get("conn_status") == "down":
            return {"message": f"Preview failed: {target} is offline"}
        return {"message": self._render_cli(self.packages[entry["pkg"]])}

    def _commit_preview(self, m, p):
        data = p.get("data") or {}
        source = data.get("preview_taskid")
        if isinstance(source, list):
            source = source[0]
        if source not in self.previews:
            raise _MockError(-3, "No preview cache found for this task")
        targets = self._pkg_targets(data)

        def done(ok):
            for t in ok:
                self.pkg_status[t["name"]] = "installed"
                self.devices[t["name"]]["conf_status"] = "insync"

        for t in targets:
            t["detail"] = "Installed from preview cache"
        return {"task": self._new_task("Install from preview", "security console", targets, done)}

    # ---------------------------------------------------------------- scripts
    def _script_add(self, m, p):
        self._require_lock()
        data = p.get("data") or {}
        name = data.get("name")
        if not name or not data.get("content"):
            raise _MockError(-10, "name and content are required")
        if name in self.scripts:
            raise _MockError(-2, "Object already exists")
        self.scripts[name] = {k: data.get(k, "") for k in ("name", "type", "target", "desc", "content")}
        return {"name": name}

    def _script_delete(self, m, p):
        self._require_lock()
        if m.group(1) not in self.scripts:
            raise _MockError(-3, "Object does not exist")
        del self.scripts[m.group(1)]

    def _script_run(self, m, p):
        data = p.get("data") or {}
        name = data.get("script")
        if name not in self.scripts:
            raise _MockError(-3, "Script not found")
        targets = self._pkg_targets(data)
        script = self.scripts[name]

        def done(ok):
            for t in ok:
                dev = self.devices[t["name"]]
                if script["content"].strip().startswith("get system status"):
                    out = (f"{dev['hostname']} $ get system status\nVersion: {dev['platform_str']} "
                           f"v{dev['os_ver'][0]}.{dev['mr']}.{dev['patch']},build{dev['build']}\n"
                           f"Serial-Number: {dev['sn']}\nHostname: {dev['hostname']}\nOperation Mode: NAT\n"
                           f"Current HA mode: {dev['ha_mode']}\n")
                else:
                    out = "\n".join(f"{dev['hostname']} $ {line}" for line in script["content"].splitlines())
                    out += f"\n{dev['hostname']} $ end\n"
                self.script_logs[t["name"]] = {
                    "log_id": next(self._log_ids), "script_name": name,
                    "exec_time": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "content": f"Starting log (Run on device)\n\n{out}\n\nRunning script({name}) on DB success",
                }

        for t in targets:
            t["detail"] = "Script executed"
        return {"task": self._new_task(f"Run script {name}", "device manager", targets, done)}

    def _script_log(self, m, p):
        dev = m.group(1)
        if dev not in self.script_logs:
            raise _MockError(-3, "No script log for this device")
        return copy.deepcopy(self.script_logs[dev])

    # ------------------------------------------------------------------ tasks
    def _task_list(self, m, p):
        items = [{k: v for k, v in self._task_view(tid).items() if k != "line"} for tid in self.tasks]
        items.sort(key=lambda t: t["id"], reverse=True)
        start, count = (p.get("range") or [0, 50])[:2]
        return items[start:start + count]
