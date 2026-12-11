"""FastAPI backend for the FortiManager API Showcase.

The browser only talks to this backend. The backend holds the FortiManager
credentials, calls the JSON-RPC API, and returns both the result and the exact
API calls it made (so the UI can show them).
"""

from __future__ import annotations

import asyncio
import time
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any
from collections.abc import Awaitable

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import services as svc
from .config import Settings, env_values, settings_from_form, settings_view
from .envfile import ENV_PATH, update_env
from .fmg.client import FMGClient, FMGError, start_recording, stop_recording

load_dotenv()
STATIC_DIR = Path(__file__).parent / "static"
WS_CACHE_SECONDS = 60


def build_client(settings: Settings) -> tuple[FMGClient, Any]:
    """Create the JSON-RPC client (and its transport) for the given settings."""
    if settings.mock:
        from .fmg.mock import MockFMG

        transport: Any = MockFMG(task_seconds=settings.mock_task_seconds)
        return FMGClient(transport, username="api-admin", password="mock"), transport
    from .fmg.transport import HttpTransport

    transport = HttpTransport(settings.fmg_host, settings.verify_ssl, settings.timeout)
    client = FMGClient(transport, api_key=settings.api_key, username=settings.username, password=settings.password)
    return client, transport


async def close_client(client: FMGClient, transport: Any) -> None:
    try:
        await client.logout()
    except Exception:
        pass
    if hasattr(transport, "aclose"):
        try:
            await transport.aclose()
        except Exception:
            pass


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = Settings.from_env()
    try:
        settings.validate()
    except RuntimeError:
        # Incomplete .env: start in mock mode so the Setup page can be used to fix it.
        settings = replace(settings, mock=True)
    client, transport = build_client(settings)
    app.state.settings = settings
    app.state.fmg = client
    app.state.transport = transport
    app.state.ws_cache = {"mode": None, "at": 0.0}
    app.state.swap_lock = asyncio.Lock()
    try:
        yield
    finally:
        await close_client(app.state.fmg, app.state.transport)


app = FastAPI(title="FortiManager API Showcase", version="1.0.0", lifespan=lifespan)


# ----------------------------------------------------------------- plumbing
def fmg(request: Request) -> FMGClient:
    return request.app.state.fmg


def settings(request: Request) -> Settings:
    return request.app.state.settings


def require_write(request: Request) -> None:
    if request.app.state.settings.read_only:
        raise HTTPException(status_code=403, detail="Read-only mode is on (READ_ONLY=true). Changes are disabled.")


async def ws_enabled(request: Request) -> bool:
    """Is FortiManager workspace mode on? (cached; decides lock/commit/unlock)."""
    cache = request.app.state.ws_cache
    if cache["mode"] is None or time.monotonic() - cache["at"] > WS_CACHE_SECONDS:
        stop_recording()
        cache["mode"] = await svc.workspace_mode(request.app.state.fmg)
        cache["at"] = time.monotonic()
    return cache["mode"] not in ("disabled", "unknown")


async def respond(work: Awaitable[Any], record: bool = True) -> Any:
    calls = start_recording() if record else []
    if not record:
        stop_recording()
    try:
        data = await work
        return {"data": data, "api_calls": calls}
    except FMGError as err:
        return JSONResponse(
            status_code=502,
            content={"error": str(err), "code": err.code, "url": err.url, "api_calls": calls},
        )
    except ValueError as err:
        return JSONResponse(status_code=400, content={"error": str(err), "api_calls": calls})


AdomQ = Query(None, description="ADOM name (defaults to FMG_ADOM)")


def adom_of(request: Request, adom: str | None) -> str:
    return adom or request.app.state.settings.default_adom


# ------------------------------------------------------------------ models
class Target(BaseModel):
    name: str
    vdom: str = "root"


class ScopeBody(BaseModel):
    scope: list[Target] = Field(default_factory=list)


class PackageBody(BaseModel):
    name: str
    scope: list[Target] = Field(default_factory=list)


class PolicyBody(BaseModel):
    name: str
    srcintf: list[str] = ["any"]
    dstintf: list[str] = ["any"]
    srcaddr: list[str] = ["all"]
    dstaddr: list[str] = ["all"]
    service: list[str] = ["ALL"]
    action: str = "accept"
    schedule: list[str] = ["always"]
    nat: str = "disable"
    logtraffic: str = "all"
    status: str = "enable"
    comments: str = ""


class MoveBody(BaseModel):
    target: int
    option: str = "before"


class InstallBody(BaseModel):
    pkg: str
    scope: list[Target]


class CommitBody(BaseModel):
    scope: list[Target]
    install_task: int | None = None


class CancelBody(BaseModel):
    install_task: int | None = None


class UpgradeBody(BaseModel):
    devices: list[Target]
    image: str = Field(..., description="Version with build, e.g. 7.4-b2795")
    preview: bool = True
    schedule_time: str | None = None


class ScriptBody(BaseModel):
    name: str
    content: str
    desc: str = ""
    type: str = "cli"
    target: str = "remote"


class RawBody(BaseModel):
    method: str = "get"
    url: str
    params: dict[str, Any] = Field(default_factory=dict)


def _targets(items: list[Target]) -> list[dict]:
    return [t.model_dump() for t in items]


# ------------------------------------------------------------------ routes
@app.get("/api/meta")
async def meta(request: Request, c: FMGClient = Depends(fmg), s: Settings = Depends(settings)):
    async def work():
        status = await svc.system_status(c)
        mode = await svc.workspace_mode(c)
        request.app.state.ws_cache = {"mode": mode, "at": time.monotonic()}
        return {
            "mode": "mock" if s.mock else "live",
            "host": s.fmg_host or "mock-fortimanager",
            "auth": s.auth_mode,
            "read_only": s.read_only,
            "default_adom": s.default_adom,
            "workspace_mode": mode,
            "status": status,
        }

    return await respond(work())


class ConfigBody(BaseModel):
    host: str = ""
    port: int = Field(443, ge=1, le=65535)
    auth: str = Field("session", pattern="^(session|token)$")
    username: str = ""
    password: str = ""  # empty = keep the saved password
    api_key: str = ""  # empty = keep the saved key
    verify_ssl: bool = False
    adom: str = "root"
    read_only: bool = True
    mock: bool = False


def _require_web_setup(request: Request) -> None:
    if not request.app.state.settings.allow_web_setup:
        raise HTTPException(status_code=403, detail="Web setup is disabled (ALLOW_WEB_SETUP=false). Edit .env instead.")


@app.get("/api/config")
async def config(s: Settings = Depends(settings)):
    """Connection settings as loaded (never includes the password or API key)."""
    return {"data": settings_view(s, str(ENV_PATH), ENV_PATH.exists()), "api_calls": []}


@app.post("/api/config/test", dependencies=[Depends(_require_web_setup)])
async def config_test(body: ConfigBody, request: Request):
    """Try the settings from the form without saving them."""
    try:
        candidate = settings_from_form(request.app.state.settings, body.model_dump())
    except ValueError as err:
        return JSONResponse(status_code=400, content={"error": str(err), "api_calls": []})
    client, transport = build_client(candidate)

    async def work():
        try:
            status = await svc.system_status(client)
            adoms = [a["name"] for a in await svc.list_adoms(client)]
            return {"status": status, "adoms": adoms, "mode": "mock" if candidate.mock else "live"}
        finally:
            await close_client(client, transport)

    return await respond(work())


@app.post("/api/config", dependencies=[Depends(_require_web_setup)])
async def config_save(body: ConfigBody, request: Request):
    """Save the settings to .env and reconnect right away (no restart needed)."""
    try:
        new = settings_from_form(request.app.state.settings, body.model_dump())
    except ValueError as err:
        return JSONResponse(status_code=400, content={"error": str(err), "api_calls": []})
    values = env_values(new, body.model_dump())
    try:
        update_env(values)
    except OSError as err:
        return JSONResponse(status_code=500, content={"error": f"Could not write .env: {err}", "api_calls": []})

    async with request.app.state.swap_lock:
        old_client, old_transport = request.app.state.fmg, request.app.state.transport
        client, transport = build_client(new)
        request.app.state.settings = new
        request.app.state.fmg = client
        request.app.state.transport = transport
        request.app.state.ws_cache = {"mode": None, "at": 0.0}
        await close_client(old_client, old_transport)
    return {"data": settings_view(new, str(ENV_PATH), ENV_PATH.exists()), "api_calls": []}


@app.get("/api/adoms")
async def adoms(c: FMGClient = Depends(fmg)):
    return await respond(svc.list_adoms(c))


@app.get("/api/workspace")
async def workspace(request: Request, adom: str | None = AdomQ, c: FMGClient = Depends(fmg)):
    async def work():
        return {"mode": await svc.workspace_mode(c), "locks": await svc.lock_info(c, adom_of(request, adom))}

    return await respond(work())


# Devices & firmware -------------------------------------------------------
@app.get("/api/devices")
async def devices(request: Request, adom: str | None = AdomQ, c: FMGClient = Depends(fmg)):
    return await respond(svc.list_devices(c, adom_of(request, adom)))


@app.post("/api/devices/{name}/refresh")
async def refresh_device(name: str, request: Request, adom: str | None = AdomQ, c: FMGClient = Depends(fmg)):
    return await respond(_task(svc.refresh_device(c, adom_of(request, adom), name)))


@app.get("/api/firmware")
async def firmware(request: Request, adom: str | None = AdomQ, c: FMGClient = Depends(fmg)):
    return await respond(svc.firmware_summary(c, adom_of(request, adom)))


@app.post("/api/firmware/upgrade", dependencies=[Depends(require_write)])
async def firmware_upgrade(body: UpgradeBody, request: Request, adom: str | None = AdomQ, c: FMGClient = Depends(fmg)):
    work = svc.upgrade_firmware(
        c, adom_of(request, adom), _targets(body.devices), body.image, body.preview, body.schedule_time
    )
    return await respond(_task(work))


# Policy packages ----------------------------------------------------------
@app.get("/api/packages/stats")
async def package_stats(request: Request, adom: str | None = AdomQ, c: FMGClient = Depends(fmg)):
    return await respond(svc.package_stats(c, adom_of(request, adom)))


@app.get("/api/packages")
async def packages(request: Request, adom: str | None = AdomQ, c: FMGClient = Depends(fmg)):
    return await respond(svc.list_packages(c, adom_of(request, adom)))


@app.post("/api/packages", dependencies=[Depends(require_write)])
async def create_package(body: PackageBody, request: Request, adom: str | None = AdomQ, c: FMGClient = Depends(fmg)):
    ws = await ws_enabled(request)
    return await respond(svc.create_package(c, adom_of(request, adom), body.name, _targets(body.scope), ws))


@app.put("/api/packages/scope", dependencies=[Depends(require_write)])
async def package_scope(body: ScopeBody, request: Request, pkg: str = Query(...), adom: str | None = AdomQ,
                        c: FMGClient = Depends(fmg)):
    ws = await ws_enabled(request)
    return await respond(svc.set_package_scope(c, adom_of(request, adom), pkg, _targets(body.scope), ws))


@app.delete("/api/packages", dependencies=[Depends(require_write)])
async def delete_package(request: Request, pkg: str = Query(...), adom: str | None = AdomQ,
                         c: FMGClient = Depends(fmg)):
    ws = await ws_enabled(request)
    return await respond(svc.delete_package(c, adom_of(request, adom), pkg, ws))


@app.get("/api/objects")
async def objects(request: Request, adom: str | None = AdomQ, c: FMGClient = Depends(fmg)):
    return await respond(svc.policy_objects(c, adom_of(request, adom)))


@app.get("/api/policies")
async def policies(request: Request, pkg: str = Query(...), adom: str | None = AdomQ, c: FMGClient = Depends(fmg)):
    return await respond(svc.list_policies(c, adom_of(request, adom), pkg))


@app.post("/api/policies", dependencies=[Depends(require_write)])
async def add_policy(body: PolicyBody, request: Request, pkg: str = Query(...), adom: str | None = AdomQ,
                     c: FMGClient = Depends(fmg)):
    ws = await ws_enabled(request)
    return await respond(svc.add_policy(c, adom_of(request, adom), pkg, body.model_dump(), ws))


@app.patch("/api/policies/{policyid}", dependencies=[Depends(require_write)])
async def update_policy(policyid: int, changes: dict[str, Any], request: Request, pkg: str = Query(...),
                        adom: str | None = AdomQ, c: FMGClient = Depends(fmg)):
    ws = await ws_enabled(request)
    return await respond(svc.update_policy(c, adom_of(request, adom), pkg, policyid, changes, ws))


@app.delete("/api/policies/{policyid}", dependencies=[Depends(require_write)])
async def delete_policy(policyid: int, request: Request, pkg: str = Query(...), adom: str | None = AdomQ,
                        c: FMGClient = Depends(fmg)):
    ws = await ws_enabled(request)
    return await respond(svc.delete_policy(c, adom_of(request, adom), pkg, policyid, ws))


@app.post("/api/policies/{policyid}/move", dependencies=[Depends(require_write)])
async def move_policy(policyid: int, body: MoveBody, request: Request, pkg: str = Query(...),
                      adom: str | None = AdomQ, c: FMGClient = Depends(fmg)):
    ws = await ws_enabled(request)
    return await respond(svc.move_policy(c, adom_of(request, adom), pkg, policyid, body.target, body.option, ws))


# Install -------------------------------------------------------------------
@app.post("/api/install/preview", dependencies=[Depends(require_write)])
async def install_preview(body: InstallBody, request: Request, adom: str | None = AdomQ, c: FMGClient = Depends(fmg),
                          s: Settings = Depends(settings)):
    interval = 0.5 if s.mock else 2
    return await respond(
        svc.preview_install(c, adom_of(request, adom), body.pkg, _targets(body.scope), s.task_timeout, interval)
    )


@app.post("/api/install/commit", dependencies=[Depends(require_write)])
async def install_commit(body: CommitBody, request: Request, adom: str | None = AdomQ, c: FMGClient = Depends(fmg)):
    return await respond(_task(svc.commit_preview(c, adom_of(request, adom), _targets(body.scope), body.install_task)))


@app.post("/api/install/cancel", dependencies=[Depends(require_write)])
async def install_cancel(body: CancelBody, request: Request, adom: str | None = AdomQ, c: FMGClient = Depends(fmg)):
    return await respond(svc.cancel_preview(c, adom_of(request, adom), body.install_task))


@app.post("/api/install", dependencies=[Depends(require_write)])
async def install(body: InstallBody, request: Request, adom: str | None = AdomQ, c: FMGClient = Depends(fmg)):
    return await respond(_task(svc.install_package(c, adom_of(request, adom), body.pkg, _targets(body.scope))))


# Scripts -------------------------------------------------------------------
@app.get("/api/scripts")
async def scripts(request: Request, adom: str | None = AdomQ, c: FMGClient = Depends(fmg)):
    return await respond(svc.list_scripts(c, adom_of(request, adom)))


@app.post("/api/scripts", dependencies=[Depends(require_write)])
async def create_script(body: ScriptBody, request: Request, adom: str | None = AdomQ, c: FMGClient = Depends(fmg)):
    ws = await ws_enabled(request)
    return await respond(svc.create_script(c, adom_of(request, adom), body.model_dump(), ws))


@app.delete("/api/scripts/{name}", dependencies=[Depends(require_write)])
async def delete_script(name: str, request: Request, adom: str | None = AdomQ, c: FMGClient = Depends(fmg)):
    ws = await ws_enabled(request)
    return await respond(svc.delete_script(c, adom_of(request, adom), name, ws))


@app.post("/api/scripts/{name}/run", dependencies=[Depends(require_write)])
async def run_script(name: str, body: ScopeBody, request: Request, adom: str | None = AdomQ,
                     c: FMGClient = Depends(fmg)):
    return await respond(_task(svc.run_script(c, adom_of(request, adom), name, _targets(body.scope))))


@app.get("/api/scripts/output")
async def script_output(request: Request, device: str = Query(...), adom: str | None = AdomQ,
                        c: FMGClient = Depends(fmg)):
    return await respond(svc.script_output(c, adom_of(request, adom), device))


# Tasks -----------------------------------------------------------------------
@app.get("/api/tasks")
async def tasks(limit: int = Query(50, ge=1, le=500), quiet: bool = False, c: FMGClient = Depends(fmg)):
    return await respond(svc.list_tasks(c, limit), record=not quiet)


@app.get("/api/tasks/{task_id}")
async def task(task_id: int, quiet: bool = False, c: FMGClient = Depends(fmg)):
    return await respond(svc.get_task(c, task_id), record=not quiet)


# API explorer ----------------------------------------------------------------
@app.post("/api/raw")
async def raw(body: RawBody, request: Request, c: FMGClient = Depends(fmg)):
    method = body.method.lower()
    if method not in {"get", "add", "set", "update", "delete", "exec", "move", "clone"}:
        raise HTTPException(status_code=400, detail=f"Unsupported method: {body.method}")
    if method != "get":
        require_write(request)
    if body.url.startswith(("/sys/login", "/sys/logout")):
        raise HTTPException(status_code=400, detail="Login/logout is handled by the backend")
    params = {k: v for k, v in body.params.items() if k not in ("url", "session")}
    return await respond(c.request(method, body.url, **params))


async def _task(work: Awaitable[int | None]) -> dict:
    return {"task_id": await work}


# Frontend --------------------------------------------------------------------
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/", include_in_schema=False)
async def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/healthz", include_in_schema=False)
async def healthz():
    return {"ok": True}
