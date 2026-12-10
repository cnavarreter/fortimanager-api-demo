# FortiManager API Showcase

A small web app that demonstrates **FortiManager 8.0 JSON-RPC API automation** against a FortiManager managing FortiGates:
device inventory, firmware status and upgrades, policy package management and install, CLI script execution, and task monitoring.

Every action shows the **exact JSON-RPC request and response** in a built-in API console (with *Copy as curl*), so the app doubles as a live teaching aid for the API.

![Inventory](docs/inventory.png)

- **Backend:** Python + FastAPI. It holds the FortiManager credentials and talks to `https://<fmg>/jsonrpc`.
- **Frontend:** a plain HTML/JS page served by the backend (no build step).
- **Mock mode:** a built-in FortiManager simulator, so you can run the demo (and CI) without a lab.

Author: Cesar Navarrete (cenavar@gmail.com)

---

## Features and the API calls behind them

| Area | What it shows | FortiManager API (8.0) |
|---|---|---|
| Login | Session or token auth | `exec /sys/login/user`, `exec /sys/logout`, or `Authorization: Bearer <api key>` |
| Inventory | Devices, serials, IPs, connection and config-sync status, HA | `get /dvmdb/adom/{adom}/device` · refresh: `exec /dvm/cmd/update/device` |
| Firmware | Versions per platform, drift from the fleet baseline, upgrades (preview or real, optionally scheduled) | device fields `os_ver`/`mr`/`patch`/`build` · `exec /um/image/upgrade/ext` |
| Policy packages | Packages and folders, install targets, install status | `/pm/pkg/adom/{adom}` · `get /pm/config/adom/{adom}/_package/status` |
| Policies | List, add, enable/disable, reorder, delete | `/pm/config/adom/{adom}/pkg/{pkg}/firewall/policy` (`get`/`add`/`update`/`delete`/`move`) |
| Workspace mode | Automatic **lock → change → commit → unlock** | `exec /dvmdb/adom/{adom}/workspace/lock`, `commit`, `unlock` |
| Install | **Preview** (CLI that would be pushed), then install from preview or cancel; or install directly | `exec /securityconsole/install/package` (`preview` flag) → `exec /securityconsole/install/preview` → `exec /securityconsole/preview/result` → `exec /securityconsole/package/commit` or `.../package/cancel/install` |
| CLI scripts | Create, run on selected devices, read output | `/pm/config/adom/{adom}/obj/fmg/script` · `exec /dvmdb/adom/{adom}/script/execute` · `get /dvmdb/adom/{adom}/script/log/latest/device/{device}` |
| Tasks | Live progress and per-device results | `get /task/task`, `get /task/task/{id}`, `get /task/task/{id}/line` |
| API explorer | Send any JSON-RPC request, with ready-made examples (fields, filter, count, syntax, sorting) | any URL |

![Policy packages with the API console](docs/packages-console.png)

---

## Quick start (mock mode, no FortiManager needed)

```bash
git clone https://github.com/cnavarreter/fortimanager-api-demo.git
cd fortimanager-api-demo
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env            # leave FMG_HOST empty = mock mode
uvicorn app.main:app --reload --port 10000
```

Open http://127.0.0.1:10000. To try write actions in mock mode, set `READ_ONLY=false` in `.env`.

## Connect to your FortiManager

### 1. Create an API admin on FortiManager

1. **System Settings → Admin Profiles → Create New**: give only the permissions the demo needs (Device Manager, Policy & Objects, and script/install rights if you will use them).
2. **System Settings → Administrators → Create New**:
   - Assign the profile and the ADOM(s) to show.
   - Set **JSON API Access** to *Read* (inventory only) or *Read-Write* (packages, installs, scripts, upgrades).
   - Restrict **Trusted Hosts** to the machine running this app.
   - Either use a password (session login), or create a **REST API admin** and generate an **API key** (token auth).

### 2. Enter the connection settings in the app

Start the app (see Quick start) and open the **Setup** tab. Enter the FortiManager IP and HTTPS port, choose username/password or API key, pick the default ADOM and options, then click **Test connection** and **Save and connect**. The app writes your settings to `.env` and reconnects straight away, with no restart. Saved passwords and API keys are never sent back to the browser; leave those fields empty to keep them.

The Setup tab also shows the connection status, a troubleshooting table, and curl commands to test the login from Terminal. It opens automatically when the FortiManager can't be reached.

> The Setup page can change the connection, so the app should only be reachable by you. By default uvicorn listens on `127.0.0.1` only. If you expose it (for example `--host 0.0.0.0` or Docker), set `ALLOW_WEB_SETUP=false` in `.env` to turn the form off.

#### Or edit `.env` by hand

| Variable | Description | Default |
|---|---|---|
| `FMG_HOST` | FortiManager IP or FQDN, with `:port` if not 443. Empty → mock mode | — |
| `FMG_API_KEY` | API key (sent as `Authorization: Bearer …`) | — |
| `FMG_USERNAME` / `FMG_PASSWORD` | JSON API admin for session login (used if no API key) | — |
| `FMG_VERIFY_SSL` | Verify the FortiManager certificate | `false` |
| `FMG_ADOM` | ADOM selected at startup | `root` |
| `READ_ONLY` | Block all changes. Turn off only when you want to demo writes | `true` |
| `FMG_MOCK` | Force mock mode | auto |
| `ALLOW_WEB_SETUP` | Allow the Setup page to change the connection | `true` |
| `TASK_TIMEOUT` | Seconds to wait for tasks during install preview | `180` |

Restart the app after editing `.env` by hand.

### With Docker

```bash
cp .env.example .env   # fill in
docker compose up --build
```

---

## Continuous integration

`.env` is in `.gitignore`, so credentials never get committed. The GitHub Actions workflow (`.github/workflows/ci.yml`) lints, runs the tests against the mock FortiManager, and builds the Docker image on every push and pull request.

## Run the tests

```bash
pip install -r requirements-dev.txt
ruff check app tests
pytest -q
```

---

## Project layout

```
app/
  main.py          FastAPI routes; returns {"data": ..., "api_calls": [...]} for every action
  services.py      FortiManager workflows (inventory, firmware, packages, install, scripts, tasks)
  config.py        Settings from environment / .env
  fmg/
    client.py      Async JSON-RPC client: login/session or token, error handling, call recording, secret masking
    transport.py   httpx transport to https://<fmg>/jsonrpc
    mock.py        In-memory FortiManager simulator (mock mode and tests)
  static/          index.html, app.js, styles.css
tests/             Workflow tests (mock) and API tests (FastAPI TestClient)
```

## Things to verify in your lab (FortiManager 8.0.x)

The endpoints come from the FortiManager 8.0.3 JSON API reference on FNDN. A few behaviours are best confirmed against your own box:

- **Install preview task IDs.** `install/preview` gets the task ID from `install/package` (preview flag), and `preview/result` gets the task ID from `install/preview`. If your build expects a different ID, adjust `preview_install()` in `app/services.py`. If the first attempt fails, the code already retries `preview/result` without a task ID.
- **Token auth.** Bearer API keys need a REST API admin. If token calls fail, try username/password first to rule out permissions.
- **Workspace mode** is read from `get /cli/global/system/global` (`workspace-mode`). In *workflow* mode, changes also need session approval, which this demo doesn't cover.
- **Firmware image string.** `um/image/upgrade/ext` expects a version with build number (e.g. `7.4-b2795`). Use *Preview only* first.

## Safety notes

- `READ_ONLY=true` by default: every change, including `exec` calls from the API explorer, returns 403.
- Every write action in the UI asks for confirmation, and preview options are on by default.
- Passwords, session tokens and API keys are masked in the API console.
- Use a dedicated API admin with the minimum profile and trusted-host restrictions.
