'use strict';

/* FortiManager API Showcase: frontend (vanilla JS, no build step). */

const $ = (sel, el = document) => el.querySelector(sel);
const $$ = (sel, el = document) => [...el.querySelectorAll(sel)];
const esc = (v) => String(v ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const list = (v) => (Array.isArray(v) ? v : v == null || v === '' ? [] : [v]);
const chips = (v) => list(v).map((x) => `<span class="chip">${esc(x)}</span>`).join('') || '<span class="muted">—</span>';
const fmtTime = (ts) => (ts ? new Date(ts * 1000).toLocaleString() : '—');

const state = {
  meta: null,
  adom: null,
  devices: [],
  firmware: null,
  packages: [],
  selectedPkg: null,
  policies: [],
  objects: null,
  preview: null,
  scripts: [],
  tasks: [],
  selectedTask: null,
  calls: [],
  loaded: {},
};

/* ------------------------------------------------------------------ API */
async function api(method, path, body, { quiet = false } = {}) {
  const res = await fetch(path, {
    method,
    headers: body ? { 'Content-Type': 'application/json' } : {},
    body: body ? JSON.stringify(body) : undefined,
  });
  let json = {};
  try { json = await res.json(); } catch { /* empty body */ }
  if (!quiet) logCalls(json.api_calls || []);
  if (!res.ok) {
    const detail = json.error || (typeof json.detail === 'string' ? json.detail : JSON.stringify(json.detail)) || res.statusText;
    const code = json.code != null ? ` (code ${json.code})` : '';
    throw new Error(`${detail}${code}`);
  }
  return json.data;
}

function withAdom(path, params = {}) {
  const url = new URL(path, location.origin);
  if (state.adom) url.searchParams.set('adom', state.adom);
  for (const [k, v] of Object.entries(params)) if (v != null) url.searchParams.set(k, v);
  return url.pathname + url.search;
}

async function guard(fn, successMsg) {
  try {
    const result = await fn();
    if (successMsg) toast(successMsg, 'ok');
    return result;
  } catch (err) {
    toast(err.message, 'err', 8000);
    return undefined;
  }
}

/* -------------------------------------------------------------- console */
function logCalls(calls) {
  for (const call of calls) {
    state.calls.unshift(call);
    $('#console-list').prepend(renderCall(call));
  }
  state.calls = state.calls.slice(0, 300);
  const items = $$('#console-list .call');
  items.slice(300).forEach((el) => el.remove());
  $('#call-count').textContent = state.calls.length;
}

function renderCall(call) {
  const el = document.createElement('div');
  el.className = 'call';
  const code = call.status && call.status.code != null ? call.status.code : call.error ? 'ERR' : '';
  const ok = code === 0;
  el.innerHTML = `
    <div class="call-head">
      <span class="method m-${esc(call.method)}">${esc(call.method)}</span>
      <span class="url" title="${esc(call.url)}">${esc(call.url)}</span>
      <span class="status ${ok ? 's-ok' : 's-err'}">${esc(code)}</span>
      <span class="muted small">${esc(call.duration_ms)} ms</span>
    </div>
    <div class="call-body hidden">
      <div class="lbl">Request → POST /jsonrpc <button class="btn small ghost" data-copy="curl">Copy as curl</button></div>
      <pre class="code">${esc(JSON.stringify(call.request, null, 2))}</pre>
      <div class="lbl">Response ${call.status && call.status.message ? '· ' + esc(call.status.message) : ''}</div>
      <pre class="code">${esc(call.error || JSON.stringify(call.response, null, 2))}</pre>
    </div>`;
  $('.call-head', el).addEventListener('click', () => $('.call-body', el).classList.toggle('hidden'));
  $('[data-copy]', el).addEventListener('click', async (e) => {
    e.stopPropagation();
    await navigator.clipboard.writeText(curlFor(call));
    toast('curl command copied', 'ok', 2000);
  });
  return el;
}

function curlFor(call) {
  const host = state.meta && state.meta.mode === 'live' ? state.meta.host : '<fmg-host>';
  const body = JSON.parse(JSON.stringify(call.request));
  const headers = [`-H 'Content-Type: application/json'`];
  if (call.auth === 'token') headers.push(`-H "Authorization: Bearer $FMG_API_KEY"`);
  else if ('session' in body) body.session = '$SESSION';
  const json = JSON.stringify(body).replace(/'/g, `'\\''`).replace('"$SESSION"', `"'"$SESSION"'"`);
  return `curl -sk -X POST 'https://${host}/jsonrpc' ${headers.join(' ')} -d '${json}'`;
}

/* ------------------------------------------------------- toasts & tasks */
function toast(message, type = 'info', timeout = 4000) {
  const el = document.createElement('div');
  el.className = `toast ${type}`;
  el.innerHTML = `<div class="t-head"><span>${esc(message)}</span><button>✕</button></div>`;
  $('button', el).onclick = () => el.remove();
  $('#toasts').append(el);
  if (timeout) setTimeout(() => el.remove(), timeout);
}

const TERMINAL = ['done', 'error', 'cancelled', 'aborted', 'warning', 'to_continue'];

function trackTask(taskId, label, onDone) {
  if (!taskId) {
    toast(`${label}: request accepted (no task ID returned)`, 'ok');
    if (onDone) onDone(null);
    return;
  }
  const el = document.createElement('div');
  el.className = 'toast';
  el.innerHTML = `
    <div class="t-head"><span>${esc(label)}</span><button>✕</button></div>
    <div class="t-sub">Task #${taskId} · <span class="t-state">pending</span> · <a data-open-task="${taskId}">details</a></div>
    <div class="bar"><span style="width:0%"></span></div>`;
  $('button', el).onclick = () => { el.remove(); clearInterval(timer); };
  $('[data-open-task]', el).onclick = () => { switchTab('tasks'); showTask(taskId); };
  $('#toasts').append(el);

  const poll = async () => {
    let task;
    try { task = await api('GET', `/api/tasks/${taskId}?quiet=1`, null, { quiet: true }); } catch { return; }
    $('.t-state', el).textContent = `${task.state} · ${task.percent ?? 0}%`;
    $('.bar span', el).style.width = `${task.percent ?? 0}%`;
    if (TERMINAL.includes(task.state)) {
      clearInterval(timer);
      const failed = ['error', 'aborted', 'cancelled'].includes(task.state) || task.num_err > 0;
      el.classList.add(failed ? 'err' : 'ok');
      setTimeout(() => el.remove(), failed ? 15000 : 6000);
      if (onDone) onDone(task);
      if (state.loaded.tasks) loadTasksQuiet();
    }
  };
  const timer = setInterval(poll, 1500);
  poll();
}

/* ---------------------------------------------------------------- modal */
function openModal(title, html, okLabel, onOk) {
  const dlg = $('#modal');
  $('#modal-title').textContent = title;
  $('#modal-body').innerHTML = html + '<p class="muted small modal-error" style="color:var(--err)"></p>';
  $('#modal-ok').textContent = okLabel || 'Save';
  const form = $('#modal-form');
  form.onsubmit = async (e) => {
    if (e.submitter && e.submitter.value === 'cancel') return;
    e.preventDefault();
    const btn = $('#modal-ok');
    btn.disabled = true;
    try {
      await onOk(form);
      dlg.close();
    } catch (err) {
      $('.modal-error', form).textContent = err.message;
    } finally {
      btn.disabled = false;
    }
  };
  dlg.showModal();
}

const deviceChecks = (name, selected = [], onlyNames = null) => {
  const devs = state.devices.filter((d) => !onlyNames || onlyNames.includes(d.name));
  if (!devs.length) return '<p class="muted">No devices available.</p>';
  return `<div class="device-picks">${devs.map((d) => `
      <label class="check"><input type="checkbox" name="${name}" value="${esc(d.name)}" ${selected.includes(d.name) ? 'checked' : ''}>
        ${esc(d.name)} ${d.conn_status === 'down' ? '<span class="status s-err">down</span>' : ''}</label>`).join('')}</div>`;
};
const checked = (form, name) => $$(`input[name="${name}"]:checked`, form).map((i) => i.value);
const toScope = (names) => names.map((n) => {
  const d = state.devices.find((x) => x.name === n);
  return { name: n, vdom: (d && d.vdoms && d.vdoms[0]) || 'root' };
});

/* --------------------------------------------------------- status pills */
function pill(value) {
  const v = String(value ?? 'unknown');
  const map = {
    up: 's-ok', insync: 's-ok', installed: 's-ok', done: 's-ok', enable: 's-ok', accept: 's-ok',
    down: 's-err', error: 's-err', aborted: 's-err', deny: 's-err', outofsync: 's-warn', modified: 's-warn',
    warning: 's-warn', running: 's-info', pending: 's-info', to_continue: 's-info', disable: 's-muted',
    'never installed': 's-muted', unknown: 's-muted', cancelled: 's-muted',
  };
  return `<span class="status ${map[v] || 's-muted'}">${esc(v)}</span>`;
}

/* ----------------------------------------------------------------- tabs */
function switchTab(name) {
  $$('#tabs button').forEach((b) => b.classList.toggle('active', b.dataset.tab === name));
  $$('.tab').forEach((t) => t.classList.toggle('active', t.id === `tab-${name}`));
  location.hash = name;
  const loaders = { inventory: loadDevices, firmware: loadFirmware, packages: loadPackages, scripts: loadScripts, tasks: loadTasks };
  if (name === 'setup') { renderSetup(); return; }
  if (!state.loaded[name] && loaders[name]) loaders[name]();
}

function applyReadOnly() {
  const ro = state.meta && state.meta.read_only;
  $$('.write').forEach((b) => { b.disabled = !!ro; if (ro) b.title = 'Disabled in read-only mode'; });
}

/* ------------------------------------------------------------ inventory */
async function loadDevices() {
  const data = await guard(() => api('GET', withAdom('/api/devices')));
  if (!data) return;
  state.devices = data;
  state.loaded.inventory = true;
  renderInventory();
}

function renderInventory() {
  const d = state.devices;
  const up = d.filter((x) => x.conn_status === 'up').length;
  const oos = d.filter((x) => x.conf_status === 'outofsync').length;
  const versions = new Set(d.map((x) => x.firmware)).size;
  const ha = d.filter((x) => x.ha_mode && x.ha_mode !== 'standalone').length;
  $('#inv-cards').innerHTML = `
    <div class="card"><div class="label">Managed devices</div><div class="value">${d.length}</div><div class="sub">ADOM ${esc(state.adom)}</div></div>
    <div class="card ${d.length - up ? 'alert' : ''}"><div class="label">Connected</div><div class="value">${up}/${d.length}</div><div class="sub">${d.length - up} down</div></div>
    <div class="card ${oos ? 'alert' : ''}"><div class="label">Config out of sync</div><div class="value">${oos}</div><div class="sub">conf_status = outofsync</div></div>
    <div class="card"><div class="label">Firmware versions</div><div class="value">${versions}</div><div class="sub">distinct in this ADOM</div></div>
    <div class="card"><div class="label">HA clusters</div><div class="value">${ha}</div><div class="sub">ha_mode ≠ standalone</div></div>`;
  $('#inv-table').innerHTML = `
    <thead><tr><th>Name</th><th>Hostname</th><th>Platform</th><th>Serial</th><th>IP</th><th>Firmware</th>
      <th>Connection</th><th>Config</th><th>HA</th><th>Last checked</th><th></th></tr></thead>
    <tbody>${d.map((x) => `
      <tr>
        <td><strong>${esc(x.name)}</strong></td><td>${esc(x.hostname)}</td><td>${esc(x.platform_str)}</td>
        <td class="mono">${esc(x.sn)}</td><td class="mono">${esc(x.ip)}</td><td class="mono">${esc(x.firmware)}</td>
        <td>${pill(x.conn_status)}</td><td>${pill(x.conf_status)}</td><td>${esc(x.ha_mode)}</td>
        <td class="small">${fmtTime(x.last_checked)}</td>
        <td class="actions"><button class="btn small" data-action="refresh-device" data-name="${esc(x.name)}" title="exec /dvm/cmd/update/device">Refresh</button></td>
      </tr>`).join('')}</tbody>`;
}

/* ------------------------------------------------------------- firmware */
async function loadFirmware() {
  const data = await guard(() => api('GET', withAdom('/api/firmware')));
  if (!data) return;
  state.firmware = data;
  state.devices = data.devices;
  state.loaded.firmware = true;
  renderFirmware();
}

function renderFirmware() {
  const fw = state.firmware;
  $('#fw-platforms').innerHTML = fw.platforms.map((p) => `
    <div class="card ${p.consistent ? '' : 'alert'}">
      <div class="label">${esc(p.platform)}</div>
      <div class="sub">${Object.entries(p.versions).map(([v, n]) => `<div class="mono">${n} × ${esc(v)}</div>`).join('')}</div>
      <div class="sub">${p.consistent ? pill('insync').replace('insync', 'consistent') : '<span class="status s-warn">mixed versions</span>'}</div>
    </div>`).join('');
  const byPlatform = Object.fromEntries(fw.platforms.map((p) => [p.platform, p.most_common]));
  $('#fw-table').innerHTML = `
    <thead><tr><th><input type="checkbox" id="fw-all"></th><th>Device</th><th>Platform</th><th>Firmware</th><th>Fleet baseline</th><th>Connection</th></tr></thead>
    <tbody>${fw.devices.map((d) => {
      const drift = d.firmware !== byPlatform[d.platform_str];
      return `<tr>
        <td><input type="checkbox" name="fw-dev" value="${esc(d.name)}"></td>
        <td><strong>${esc(d.name)}</strong></td><td>${esc(d.platform_str)}</td>
        <td class="mono">${esc(d.firmware)} ${drift ? '<span class="status s-warn">differs</span>' : ''}</td>
        <td class="mono muted">${esc(byPlatform[d.platform_str])}</td><td>${pill(d.conn_status)}</td></tr>`;
    }).join('')}</tbody>`;
  $('#fw-all').onchange = (e) => $$('input[name="fw-dev"]').forEach((c) => { c.checked = e.target.checked; });
}

async function firmwareUpgrade() {
  const devices = $$('input[name="fw-dev"]:checked').map((c) => c.value);
  const image = $('#fw-image').value.trim();
  const preview = $('#fw-preview').checked;
  const schedule = $('#fw-schedule').value.trim();
  if (!devices.length) return toast('Select at least one device', 'err');
  if (!image) return toast('Enter a target image, e.g. 7.4-b2795', 'err');
  if (!preview && !confirm(`Upgrade ${devices.length} device(s) to ${image}? This will reboot them.`)) return;
  const res = await guard(() => api('POST', withAdom('/api/firmware/upgrade'), {
    devices: toScope(devices), image, preview, schedule_time: schedule || null,
  }));
  if (res) trackTask(res.task_id, `${preview ? 'Preview' : 'Upgrade'} ${image} → ${devices.length} device(s)`, () => loadFirmware());
}

/* ------------------------------------------------------------- packages */
async function loadPackages() {
  if (!state.devices.length) await loadDevices();
  const data = await guard(() => api('GET', withAdom('/api/packages')));
  if (!data) return;
  state.packages = data;
  state.loaded.packages = true;
  renderPackageList();
  loadPackageStats();
  if (state.selectedPkg && data.some((p) => p.path === state.selectedPkg)) selectPackage(state.selectedPkg, false);
  else $('#pkg-detail').innerHTML = '<div class="empty">Select a policy package.</div>';
}

async function loadPackageStats(quiet = false) {
  try {
    state.pkgStats = await api('GET', withAdom('/api/packages/stats'), null, { quiet });
  } catch (err) {
    state.pkgStats = null;
    $('#pkg-stats').innerHTML = `<div class="setup-error" style="margin-bottom:16px">Could not load package statistics: ${esc(err.message)}</div>`;
    return;
  }
  renderPackageStats();
}

function renderPackageStats() {
  const st = state.pkgStats;
  if (!st) return;
  const max = Math.max(1, ...st.packages.map((p) => p.policies || 0));
  const bars = st.packages.map((p) => `
    <div class="pkg-bar ${p.path === state.selectedPkg ? 'selected' : ''}" data-action="select-pkg" data-path="${esc(p.path)}" title="${esc(p.path)}">
      <span class="pkg-bar-name">${p.folder ? `<span class="muted">${esc(p.folder)}/</span>` : ''}${esc(p.name)}</span>
      <span class="pkg-bar-track"><span style="width:${p.policies == null ? 0 : Math.round((p.policies / max) * 100)}%"></span></span>
      <span class="pkg-bar-count">${p.policies == null ? '<span class="status s-err" title="' + esc(p.error) + '">err</span>' : p.policies}</span>
    </div>`).join('') || '<span class="muted small">No packages</span>';
  const avg = st.total_packages ? (st.total_policies / st.total_packages).toFixed(1) : '0';
  $('#pkg-stats').innerHTML = `
    <div class="pkg-stats">
      <div class="card"><div class="label">Policy packages</div><div class="value">${st.total_packages}</div><div class="sub">in ADOM ${esc(state.adom)}</div></div>
      <div class="card"><div class="label">Total policies</div><div class="value">${st.total_policies}</div><div class="sub">avg ${avg} per package</div></div>
      <div class="card pkg-per"><div class="label">Policies per package</div><div class="pkg-bars">${bars}</div></div>
    </div>`;
}

function pkgSummaryStatus(pkg) {
  const st = pkg.status.map((s) => s.status);
  if (!st.length) return 'never installed';
  if (st.includes('modified')) return 'modified';
  if (st.every((s) => s === 'installed')) return 'installed';
  return st[0];
}

function renderPackageList() {
  $('#pkg-list').innerHTML = state.packages.map((p) => `
    <div class="pkg-item ${p.path === state.selectedPkg ? 'selected' : ''}" data-action="select-pkg" data-path="${esc(p.path)}">
      ${p.folder ? `<div class="folder">📁 ${esc(p.folder)}</div>` : ''}
      <div class="name">${esc(p.name)}</div>
      <div class="meta">${p.scope.length} device(s) · ${pill(pkgSummaryStatus(p))}</div>
    </div>`).join('') || '<div class="empty">No policy packages in this ADOM.</div>';
}

async function selectPackage(path, reload = true) {
  state.selectedPkg = path;
  state.preview = null;
  renderPackageList();
  renderPackageStats();
  if (reload || !state.policies.length) {
    const data = await guard(() => api('GET', withAdom('/api/policies', { pkg: path })));
    if (!data) return;
    state.policies = data;
  }
  renderPackageDetail();
}

function renderPackageDetail() {
  const pkg = state.packages.find((p) => p.path === state.selectedPkg);
  if (!pkg) return;
  const scopeNames = pkg.scope.map((s) => s.name);
  const statusByDev = Object.fromEntries(pkg.status.map((s) => [s.device, s.status]));
  const rows = state.policies.map((p, i) => `
    <tr class="${p.status === 'disable' ? 'disabled' : ''}">
      <td class="mono">${esc(p.policyid)}</td><td><strong>${esc(p.name)}</strong>${p.comments ? `<div class="muted small">${esc(p.comments)}</div>` : ''}</td>
      <td>${chips(p.srcintf)}</td><td>${chips(p.dstintf)}</td><td>${chips(p.srcaddr)}</td><td>${chips(p.dstaddr)}</td>
      <td>${chips(p.service)}</td><td>${pill(p.action)}</td><td>${esc(p.nat)}</td><td>${pill(p.status || 'enable')}</td>
      <td class="actions">
        <button class="btn small write" data-action="pol-move" data-id="${p.policyid}" data-dir="up" ${i === 0 ? 'disabled' : ''} title="move before previous">↑</button>
        <button class="btn small write" data-action="pol-move" data-id="${p.policyid}" data-dir="down" ${i === state.policies.length - 1 ? 'disabled' : ''} title="move after next">↓</button>
        <button class="btn small write" data-action="pol-toggle" data-id="${p.policyid}">${p.status === 'disable' ? 'Enable' : 'Disable'}</button>
        <button class="btn small danger write" data-action="pol-delete" data-id="${p.policyid}">Delete</button>
      </td>
    </tr>`).join('');

  const preview = state.preview;
  const previewHtml = preview ? `
    <div class="preview-block">
      <h4>Install preview · install task #${esc(preview.install_task)} · preview task #${esc(preview.preview_task)}</h4>
      ${preview.previews.map((p) => `<div class="preview-block"><h4>${esc(p.device)} / ${esc(p.vdom)}</h4><pre class="code">${esc(p.message || '(no changes)')}</pre></div>`).join('')}
      <div class="btn-group" style="margin-top:10px">
        <button class="btn primary write" data-action="commit-preview">Install from preview</button>
        <button class="btn write" data-action="cancel-preview">Cancel preview</button>
      </div>
      <p class="muted small">Install from preview → <code>exec /securityconsole/package/commit</code>. Cancel → <code>exec /securityconsole/package/cancel/install</code>.</p>
    </div>` : '';

  $('#pkg-detail').innerHTML = `
    <div class="head">
      <div>
        <h3 style="margin:0">${esc(pkg.path)}</h3>
        <div class="muted small">Installation targets: ${pkg.scope.map((s) => `<span class="chip">${esc(s.name)}/${esc(s.vdom)} ${statusByDev[s.name] ? '· ' + esc(statusByDev[s.name]) : ''}</span>`).join('') || 'none'}</div>
      </div>
      <div class="btn-group">
        <button class="btn write" data-action="edit-scope">Edit targets</button>
        <button class="btn danger write" data-action="delete-package">Delete</button>
      </div>
    </div>
    <div class="section-head" style="margin-bottom:8px">
      <strong>Firewall policies (${state.policies.length})</strong>
      <button class="btn primary write" data-action="add-policy">Add policy</button>
    </div>
    <div class="table-wrap"><table>
      <thead><tr><th>ID</th><th>Name</th><th>From</th><th>To</th><th>Source</th><th>Destination</th><th>Service</th><th>Action</th><th>NAT</th><th>Status</th><th></th></tr></thead>
      <tbody>${rows || '<tr><td colspan="11" class="muted">No policies yet.</td></tr>'}</tbody>
    </table></div>
    <div class="panel">
      <h3>Install to devices</h3>
      <p class="muted small">Preview first (recommended): builds the CLI that would be pushed, without touching devices. Or install directly with <code>exec /securityconsole/install/package</code>.</p>
      <form id="install-form">${deviceChecks('install-dev', scopeNames, scopeNames.length ? scopeNames : null)}</form>
      <div class="btn-group">
        <button class="btn write" data-action="preview-install">Preview install</button>
        <button class="btn primary write" data-action="install-now">Install now</button>
      </div>
      ${previewHtml}
    </div>`;
  applyReadOnly();
}

async function ensureObjects() {
  if (!state.objects) state.objects = await api('GET', withAdom('/api/objects'));
  return state.objects;
}

async function addPolicyModal() {
  const obj = await guard(ensureObjects);
  if (!obj) return;
  const dl = (id, items) => `<datalist id="${id}">${items.map((i) => `<option value="${esc(i)}">`).join('')}</datalist>`;
  openModal(`Add policy to ${state.selectedPkg}`, `
    ${dl('dl-intf', obj.interfaces)}${dl('dl-addr', obj.addresses)}${dl('dl-svc', obj.services)}
    <div class="grid2">
      <label class="full">Name <input name="name" required placeholder="Allow-LAN-DNS"></label>
      <label>Incoming interface <input name="srcintf" list="dl-intf" value="any" required></label>
      <label>Outgoing interface <input name="dstintf" list="dl-intf" value="any" required></label>
      <label>Source address <input name="srcaddr" list="dl-addr" value="all" required></label>
      <label>Destination address <input name="dstaddr" list="dl-addr" value="all" required></label>
      <label>Service <input name="service" list="dl-svc" value="ALL" required></label>
      <label>Action <select name="action"><option>accept</option><option>deny</option></select></label>
      <label>NAT <select name="nat"><option>disable</option><option>enable</option></select></label>
      <label>Log traffic <select name="logtraffic"><option>all</option><option>utm</option><option>disable</option></select></label>
      <label class="full">Comments <input name="comments"></label>
    </div>
    <p class="muted small">Separate multiple values with commas. Sent as <code>add /pm/config/adom/${esc(state.adom)}/pkg/${esc(state.selectedPkg)}/firewall/policy</code>.</p>`,
  'Add policy', async (form) => {
    const f = Object.fromEntries(new FormData(form));
    const split = (v) => v.split(',').map((s) => s.trim()).filter(Boolean);
    await api('POST', withAdom('/api/policies', { pkg: state.selectedPkg }), {
      name: f.name, srcintf: split(f.srcintf), dstintf: split(f.dstintf), srcaddr: split(f.srcaddr),
      dstaddr: split(f.dstaddr), service: split(f.service), action: f.action, nat: f.nat,
      logtraffic: f.logtraffic, comments: f.comments, schedule: ['always'], status: 'enable',
    });
    toast('Policy added', 'ok');
    await refreshPackage();
  });
}

async function refreshPackage() {
  const pkgs = await guard(() => api('GET', withAdom('/api/packages')));
  if (pkgs) state.packages = pkgs;
  loadPackageStats();
  await selectPackage(state.selectedPkg);
}

async function policyAction(action, id) {
  const pkg = state.selectedPkg;
  const idx = state.policies.findIndex((p) => String(p.policyid) === String(id));
  const pol = state.policies[idx];
  if (action === 'pol-delete') {
    if (!confirm(`Delete policy ${id} (${pol.name})?`)) return;
    if (await guard(() => api('DELETE', withAdom(`/api/policies/${id}`, { pkg })), 'Policy deleted') !== undefined) await refreshPackage();
  } else if (action === 'pol-toggle') {
    const status = pol.status === 'disable' ? 'enable' : 'disable';
    if (await guard(() => api('PATCH', withAdom(`/api/policies/${id}`, { pkg }), { status }), `Policy ${status}d`) !== undefined) await refreshPackage();
  }
}

async function movePolicy(id, dir) {
  const idx = state.policies.findIndex((p) => String(p.policyid) === String(id));
  const neighbour = state.policies[dir === 'up' ? idx - 1 : idx + 1];
  if (!neighbour) return;
  const body = { target: neighbour.policyid, option: dir === 'up' ? 'before' : 'after' };
  const ok = await guard(() => api('POST', withAdom(`/api/policies/${id}/move`, { pkg: state.selectedPkg }), body));
  if (ok !== undefined) await selectPackage(state.selectedPkg);
}

function installTargets() {
  const names = checked($('#install-form'), 'install-dev');
  if (!names.length) { toast('Select at least one device', 'err'); return null; }
  return toScope(names);
}

async function previewInstall() {
  const scope = installTargets();
  if (!scope) return;
  toast('Generating install preview… (install/package → install/preview → preview/result)', 'info', 6000);
  const res = await guard(() => api('POST', withAdom('/api/install/preview'), { pkg: state.selectedPkg, scope }));
  if (!res) return;
  state.preview = { ...res, scope };
  renderPackageDetail();
}

async function commitPreview() {
  const p = state.preview;
  if (!confirm(`Install ${state.selectedPkg} to ${p.scope.map((s) => s.name).join(', ')} from the preview?`)) return;
  const res = await guard(() => api('POST', withAdom('/api/install/commit'), { scope: p.scope, install_task: p.install_task }));
  if (!res) return;
  state.preview = null;
  renderPackageDetail();
  trackTask(res.task_id, `Install ${state.selectedPkg} (from preview)`, () => { refreshPackage(); state.loaded.inventory = false; });
}

async function cancelPreview() {
  const res = await guard(() => api('POST', withAdom('/api/install/cancel'), { install_task: state.preview.install_task }), 'Preview cancelled');
  if (res === undefined) return;
  state.preview = null;
  renderPackageDetail();
}

async function installNow() {
  const scope = installTargets();
  if (!scope) return;
  if (!confirm(`Install ${state.selectedPkg} to ${scope.map((s) => s.name).join(', ')} now (no preview)?`)) return;
  const res = await guard(() => api('POST', withAdom('/api/install'), { pkg: state.selectedPkg, scope }));
  if (res) trackTask(res.task_id, `Install ${state.selectedPkg}`, () => { refreshPackage(); state.loaded.inventory = false; });
}

function newPackageModal() {
  openModal('New policy package', `
    <div class="grid2"><label class="full">Package name <input name="name" required placeholder="Branch-Lab"></label></div>
    <p class="muted small" style="margin-top:12px">Installation targets (optional)</p>
    ${deviceChecks('pkg-dev')}`,
  'Create', async (form) => {
    const name = form.name.value.trim();
    await api('POST', withAdom('/api/packages'), { name, scope: toScope(checked(form, 'pkg-dev')) });
    toast(`Package ${name} created`, 'ok');
    state.selectedPkg = name;
    await loadPackages();
    await selectPackage(name);
  });
}

function editScopeModal() {
  const pkg = state.packages.find((p) => p.path === state.selectedPkg);
  openModal(`Installation targets for ${pkg.path}`, deviceChecks('scope-dev', pkg.scope.map((s) => s.name)), 'Save', async (form) => {
    await api('PUT', withAdom('/api/packages/scope', { pkg: pkg.path }), { scope: toScope(checked(form, 'scope-dev')) });
    toast('Targets updated', 'ok');
    await loadPackages();
  });
}

async function deletePackage() {
  if (!confirm(`Delete policy package ${state.selectedPkg}? This cannot be undone.`)) return;
  const ok = await guard(() => api('DELETE', withAdom('/api/packages', { pkg: state.selectedPkg })), 'Package deleted');
  if (ok === undefined) return;
  state.selectedPkg = null;
  await loadPackages();
}

/* -------------------------------------------------------------- scripts */
async function loadScripts() {
  if (!state.devices.length) await loadDevices();
  const data = await guard(() => api('GET', withAdom('/api/scripts')));
  if (!data) return;
  state.scripts = data;
  state.loaded.scripts = true;
  $('#script-table').innerHTML = `
    <thead><tr><th>Name</th><th>Description</th><th>Type</th><th>Target</th><th>Content</th><th></th></tr></thead>
    <tbody>${data.map((s) => `
      <tr>
        <td><strong>${esc(s.name)}</strong></td><td>${esc(s.desc)}</td><td>${esc(s.type)}</td><td>${esc(s.target)}</td>
        <td><pre class="code" style="max-height:90px;padding:6px 8px">${esc(s.content)}</pre></td>
        <td class="actions">
          <button class="btn small primary write" data-action="run-script" data-name="${esc(s.name)}">Run</button>
          <button class="btn small danger write" data-action="delete-script" data-name="${esc(s.name)}">Delete</button>
        </td>
      </tr>`).join('') || '<tr><td colspan="6" class="muted">No scripts in this ADOM.</td></tr>'}</tbody>`;
  applyReadOnly();
}

function newScriptModal() {
  openModal('New CLI script', `
    <div class="grid2">
      <label>Name <input name="name" required placeholder="get-system-status"></label>
      <label>Run on <select name="target">
        <option value="remote">Remote FortiGate directly (remote)</option>
        <option value="devdb">Device database (devdb)</option>
        <option value="adomdb">Policy package / ADOM database (adomdb)</option>
      </select></label>
      <label class="full">Description <input name="desc"></label>
      <label class="full">Script content (FortiOS CLI)
        <textarea name="content" rows="8" required placeholder="get system status"></textarea></label>
    </div>`,
  'Create script', async (form) => {
    const f = Object.fromEntries(new FormData(form));
    await api('POST', withAdom('/api/scripts'), { ...f, type: 'cli' });
    toast(`Script ${f.name} created`, 'ok');
    await loadScripts();
  });
}

function runScriptModal(name) {
  openModal(`Run script "${name}"`, `<p class="muted small">Select target devices. Sent as <code>exec /dvmdb/adom/${esc(state.adom)}/script/execute</code>.</p>${deviceChecks('run-dev')}`,
    'Run script', async (form) => {
      const names = checked(form, 'run-dev');
      if (!names.length) throw new Error('Select at least one device');
      const res = await api('POST', withAdom(`/api/scripts/${encodeURIComponent(name)}/run`), { scope: toScope(names) });
      trackTask(res.task_id, `Run script ${name}`, () => showScriptOutput(name, names));
    });
}

async function showScriptOutput(name, devices) {
  const blocks = [];
  for (const dev of devices) {
    try {
      const out = await api('GET', withAdom('/api/scripts/output', { device: dev }));
      blocks.push(`<div class="preview-block"><h4>${esc(dev)} · log #${esc(out.log_id)} · ${esc(out.exec_time)}</h4><pre class="code">${esc(out.content)}</pre></div>`);
    } catch (err) {
      blocks.push(`<div class="preview-block"><h4>${esc(dev)}</h4><pre class="code">${esc(err.message)}</pre></div>`);
    }
  }
  $('#script-output').innerHTML = `<div class="panel"><h3>Output of "${esc(name)}"</h3>
    <p class="muted small">From <code>get /dvmdb/adom/${esc(state.adom)}/script/log/latest/device/{device}</code>.</p>${blocks.join('')}</div>`;
}

async function deleteScript(name) {
  if (!confirm(`Delete script ${name}?`)) return;
  if (await guard(() => api('DELETE', withAdom(`/api/scripts/${encodeURIComponent(name)}`)), 'Script deleted') !== undefined) loadScripts();
}

/* ---------------------------------------------------------------- tasks */
async function loadTasks() {
  const data = await guard(() => api('GET', '/api/tasks?limit=50'));
  if (!data) return;
  renderTasks(data);
}

async function loadTasksQuiet() {
  try {
    renderTasks(await api('GET', '/api/tasks?limit=50&quiet=1', null, { quiet: true }), true);
  } catch { /* ignore polling errors */ }
}

function renderTasks(data, quiet = false) {
  state.tasks = data;
  state.loaded.tasks = true;
  $('#task-table').innerHTML = `
    <thead><tr><th>ID</th><th>Title</th><th>Source</th><th>State</th><th>Progress</th><th>Done/Err</th><th>User</th><th>Started</th></tr></thead>
    <tbody>${data.map((t) => `
      <tr class="clickable ${String(t.id) === String(state.selectedTask) ? 'selected' : ''}" data-action="show-task" data-id="${t.id}">
        <td class="mono">${esc(t.id)}</td><td>${esc(t.title)}</td><td class="small">${esc(t.src)}</td><td>${pill(t.state)}</td>
        <td><div class="progress ${TERMINAL.includes(t.state) ? (t.num_err ? 'p-err' : 'p-ok') : ''}"><span style="width:${t.percent || 0}%"></span></div></td>
        <td class="small">${esc(t.num_done)}/${esc(t.num_err)}</td><td class="small">${esc(t.user)}</td><td class="small">${fmtTime(t.start_tm)}</td>
      </tr>`).join('') || '<tr><td colspan="8" class="muted">No tasks yet. Run an install, script or upgrade.</td></tr>'}</tbody>`;
  if (state.selectedTask) showTask(state.selectedTask, quiet);
}

async function showTask(id, quiet = false) {
  state.selectedTask = id;
  $$('#task-table tr').forEach((r) => r.classList.toggle('selected', r.dataset.id === String(id)));
  const t = await guard(() => api('GET', `/api/tasks/${id}${quiet ? '?quiet=1' : ''}`, null, { quiet }));
  if (!t) return;
  $('#task-detail').innerHTML = `
    <div class="panel">
      <h3>Task #${esc(t.id)} · ${esc(t.title)}</h3>
      <div class="form-row" style="gap:16px;margin-bottom:10px">
        <div>${pill(t.state)}</div><div class="small">${esc(t.percent)}%</div>
        <div class="small muted">src: ${esc(t.src)}</div><div class="small muted">user: ${esc(t.user)}</div>
      </div>
      <div class="table-wrap"><table>
        <thead><tr><th>Device</th><th>VDOM</th><th>State</th><th>%</th><th>Detail</th></tr></thead>
        <tbody>${(t.lines || []).map((l) => `<tr><td>${esc(l.name)}</td><td>${esc(l.vdom)}</td><td>${pill(l.state)}</td><td>${esc(l.percent)}</td><td class="small">${esc(l.detail)}</td></tr>`).join('')
          || '<tr><td colspan="5" class="muted">No lines.</td></tr>'}</tbody>
      </table></div>
    </div>`;
}

setInterval(() => {
  const active = $('#tab-tasks').classList.contains('active');
  const running = state.tasks.some((t) => !TERMINAL.includes(t.state));
  if (active && $('#tasks-auto').checked && running) loadTasksQuiet();
}, 3000);

/* ------------------------------------------------------------- explorer */
const PRESETS = [
  ['System status', 'get', '/sys/status', {}],
  ['List ADOMs', 'get', '/dvmdb/adom', { fields: ['name', 'desc'] }],
  ['Devices (selected fields)', 'get', '/dvmdb/adom/{adom}/device', { fields: ['name', 'ip', 'sn', 'platform_str', 'os_ver', 'mr', 'patch', 'build', 'conn_status', 'conf_status'], loadsub: 0 }],
  ['Count devices', 'get', '/dvmdb/adom/{adom}/device', { option: 'count' }],
  ['Filter devices (platform like %60F%)', 'get', '/dvmdb/adom/{adom}/device', { fields: ['name', 'ip', 'platform_str', 'conn_status'], filter: ['platform_str', 'like', '%60F%'], loadsub: 0 }],
  ['Policy packages', 'get', '/pm/pkg/adom/{adom}', {}],
  ['Package install status', 'get', '/pm/config/adom/{adom}/_package/status', {}],
  ['Firewall addresses', 'get', '/pm/config/adom/{adom}/obj/firewall/address', { fields: ['name', 'type', 'subnet'] }],
  ['Address table syntax', 'get', '/pm/config/adom/{adom}/obj/firewall/address', { option: 'syntax' }],
  ['CLI scripts', 'get', '/pm/config/adom/{adom}/obj/fmg/script', { fields: ['name', 'type', 'target'] }],
  ['Recent tasks', 'get', '/task/task', { sortings: [{ id: -1 }], range: [0, 10] }],
  ['Workspace lock info', 'get', '/dvmdb/adom/{adom}/workspace/lockinfo', {}],
  ['Workspace mode', 'get', '/cli/global/system/global', { fields: ['workspace-mode', 'adom-status'] }],
];

function initExplorer() {
  $('#ex-preset').innerHTML = '<option value="">— choose —</option>' + PRESETS.map((p, i) => `<option value="${i}">${esc(p[0])}</option>`).join('');
  $('#ex-preset').onchange = (e) => {
    const p = PRESETS[e.target.value];
    if (!p) return;
    $('#ex-method').value = p[1];
    $('#ex-url').value = p[2].replace('{adom}', state.adom || 'root');
    $('#ex-params').value = JSON.stringify(p[3], null, 2);
  };
}

async function explorerSend() {
  let params;
  try { params = JSON.parse($('#ex-params').value || '{}'); } catch (err) { return toast(`Params JSON: ${err.message}`, 'err'); }
  const body = { method: $('#ex-method').value, url: $('#ex-url').value.trim(), params };
  try {
    const data = await api('POST', '/api/raw', body);
    $('#ex-result').textContent = JSON.stringify(data, null, 2);
  } catch (err) {
    $('#ex-result').textContent = `Error: ${err.message}`;
  }
}


/* ---------------------------------------------------------------- setup */
function errorHint(message) {
  const m = String(message || '');
  if (/CERTIFICATE_VERIFY_FAILED|certificate verify failed/i.test(m)) {
    return 'FortiManager is using a self-signed certificate. Untick <strong>Verify TLS certificate</strong>, then test and save again.';
  }
  if (/timed out|timeout|ConnectTimeout/i.test(m)) return 'No answer from that address and port. Check the IP and port, and that a firewall or VPN is not blocking it.';
  if (/refused/i.test(m)) return 'The address answered but nothing is listening on that port. Check the HTTPS port.';
  if (/code -22|Login fail/i.test(m)) return 'Login rejected. If this user is a <strong>REST API Administrator</strong>, it can only use an API key: choose "API key" and paste the key from FortiManager (Regenerate). Otherwise check the password and that this computer\'s IP is in the user\'s Trusted Hosts.';
  if (/code -11|No permission/i.test(m)) return 'Logged in but not allowed. Set the user\'s JSON API Access to Read-Write and check its admin profile.';
  return '';
}
const hintHtml = (m) => (errorHint(m) ? `<div class="small" style="margin-top:6px;color:var(--text)">💡 ${errorHint(m)}</div>` : '');

function setupAuthToggle() {
  const form = $('#setup-form');
  const token = form.auth.value === 'token';
  $$('.auth-session', form).forEach((el) => el.classList.toggle('hidden', token));
  $$('.auth-token', form).forEach((el) => el.classList.toggle('hidden', !token));
}

function fillSetupForm(cfg) {
  const form = $('#setup-form');
  form.host.value = cfg.mode === 'live' || cfg.host_ip ? (cfg.host_ip || '') : '';
  form.port.value = cfg.port || 443;
  form.auth.value = cfg.auth === 'token' ? 'token' : 'session';
  form.username.value = cfg.username || '';
  form.password.value = '';
  form.api_key.value = '';
  form.password.placeholder = cfg.has_password && cfg.mode === 'live' ? '•••••••• saved (leave empty to keep)' : '';
  form.api_key.placeholder = cfg.has_api_key ? '•••••••• saved (leave empty to keep)' : '';
  form.adom.value = cfg.default_adom || 'root';
  form.verify_ssl.checked = !!cfg.verify_ssl;
  form.read_only.checked = cfg.read_only !== false;
  form.mock.checked = cfg.mode === 'mock' && !!cfg.host;
  setupAuthToggle();
  $('#setup-env-note').textContent = cfg.allow_web_setup === false
    ? 'Web setup is disabled (ALLOW_WEB_SETUP=false).'
    : `Saved to ${cfg.env_path || '.env'}`;
  $$('[data-action=setup-test], [data-action=setup-save]').forEach((b) => { b.disabled = cfg.allow_web_setup === false; });
}

function setupFormBody() {
  const form = $('#setup-form');
  let host = form.host.value.trim().replace(/^https?:\/\//, '').replace(/\/.*$/, '');
  let port = parseInt(form.port.value, 10) || 443;
  const m = host.match(/^([^:]+):(\d+)$/);
  if (m) { host = m[1]; port = parseInt(m[2], 10); form.host.value = host; form.port.value = port; }
  return {
    host, port, auth: form.auth.value, username: form.username.value.trim(), password: form.password.value,
    api_key: form.api_key.value.trim(), adom: form.adom.value.trim() || 'root', verify_ssl: form.verify_ssl.checked,
    read_only: form.read_only.checked, mock: form.mock.checked,
  };
}

function updateCurlExamples() {
  const form = $('#setup-form');
  const host = form.host.value.trim() || '<fmg-ip>';
  const port = parseInt(form.port.value, 10) || 443;
  const url = `https://${host}${port === 443 ? '' : ':' + port}/jsonrpc`;
  const user = form.username.value.trim() || 'your-api-user';
  $('#setup-curl-session').textContent =
    `curl -sk ${url} -H 'Content-Type: application/json' \\\n  -d '{"id":1,"method":"exec","params":[{"url":"/sys/login/user","data":{"user":"${user}","passwd":"your-password"}}]}'`;
  $('#setup-curl-token').textContent =
    `curl -sk ${url} -H 'Content-Type: application/json' \\\n  -H 'Authorization: Bearer your-api-key' \\\n  -d '{"id":1,"method":"get","params":[{"url":"/sys/status"}]}'`;
}

function renderSetupStatus(cfg) {
  const meta = state.meta;
  const s = (meta && meta.status) || {};
  const connected = !!meta && !state.metaError;
  const live = cfg.mode === 'live';
  const card = (label, value, sub = '', alert = false) =>
    `<div class="card ${alert ? 'alert' : ''}"><div class="label">${esc(label)}</div><div class="value" style="font-size:17px">${value}</div><div class="sub">${sub}</div></div>`;
  const authTxt = !live ? 'Mock' : cfg.auth === 'token' ? 'API key' : `Username (${esc(cfg.username || '?')})`;
  $('#setup-status').innerHTML = `
    ${state.metaError ? `<div class="setup-error"><strong>Connection error:</strong> ${esc(state.metaError)}${hintHtml(state.metaError)}</div>` : ''}
    <div class="cards">
      ${card('Status', connected ? '<span class="status s-ok">connected</span>' : '<span class="status s-err">not connected</span>', connected ? esc(s.Hostname || '') : 'see the error above', !connected)}
      ${card('Mode', live ? 'Live' : 'Mock', live ? 'real FortiManager' : 'built-in simulator')}
      ${card('FortiManager', `<span class="mono" style="font-size:14px">${esc(live ? cfg.host : '—')}</span>`, connected && live ? esc(s.Version || '') : '')}
      ${card('Login method', authTxt)}
      ${card('Default ADOM', esc(cfg.default_adom || 'root'))}
      ${card('Changes', cfg.read_only ? 'Read-only' : 'Allowed')}
    </div>`;
}

async function renderSetup() {
  let cfg = state.config;
  if (!cfg) {
    try { cfg = state.config = await api('GET', '/api/config', null, { quiet: true }); } catch { cfg = {}; }
  }
  if (!state.setupFilled) { fillSetupForm(cfg); state.setupFilled = true; }
  renderSetupStatus(cfg);
  updateCurlExamples();
}

function setupResult(html) { $('#setup-result').innerHTML = html; }

async function setupTest() {
  const btn = $('[data-action=setup-test]');
  btn.disabled = true;
  setupResult('<p class="muted small" style="margin-top:12px">Testing…</p>');
  try {
    const r = await api('POST', '/api/config/test', setupFormBody());
    const s = r.status || {};
    setupResult(`<div class="setup-ok"><strong>Connection works.</strong> ${esc(s.Hostname || '')} · ${esc(s.Version || '')} · ${esc(s['Serial Number'] || '')}
      <div class="small" style="margin-top:4px">ADOMs this user can see: ${(r.adoms || []).map((a) => `<span class="chip">${esc(a)}</span>`).join('') || '—'}</div>
      <div class="small" style="margin-top:4px">Click <strong>Save and connect</strong> to use these settings.</div></div>`);
  } catch (err) {
    setupResult(`<div class="setup-error"><strong>Test failed:</strong> ${esc(err.message)}${hintHtml(err.message)}</div>`);
  } finally {
    btn.disabled = false;
  }
}

async function setupSave() {
  const body = setupFormBody();
  if (!body.read_only && !body.mock && !confirm('Read-only mode is off: the app will be able to change this FortiManager. Continue?')) return;
  const btn = $('[data-action=setup-save]');
  btn.disabled = true;
  try {
    await api('POST', '/api/config', body);
    toast('Settings saved. Reconnecting…', 'ok');
    location.hash = '#setup';
    location.reload();
  } catch (err) {
    setupResult(`<div class="setup-error"><strong>Could not save:</strong> ${esc(err.message)}${hintHtml(err.message)}</div>`);
    btn.disabled = false;
  }
}

async function testConnection() {
  state.config = null;
  try {
    state.meta = await api('GET', '/api/meta');
    state.metaError = null;
  } catch (err) {
    state.metaError = err.message;
  }
  renderSetup();
}

/* ------------------------------------------------------------- actions */
const actions = {
  'reload-devices': loadDevices,
  'refresh-device': async (el) => {
    const res = await guard(() => api('POST', withAdom(`/api/devices/${encodeURIComponent(el.dataset.name)}/refresh`)));
    if (res) trackTask(res.task_id, `Refresh ${el.dataset.name}`, () => loadDevices());
  },
  'reload-firmware': loadFirmware,
  'fw-upgrade': firmwareUpgrade,
  'reload-packages': loadPackages,
  'select-pkg': (el) => selectPackage(el.dataset.path),
  'new-package': newPackageModal,
  'edit-scope': editScopeModal,
  'delete-package': deletePackage,
  'add-policy': addPolicyModal,
  'pol-delete': (el) => policyAction('pol-delete', el.dataset.id),
  'pol-toggle': (el) => policyAction('pol-toggle', el.dataset.id),
  'pol-move': (el) => movePolicy(el.dataset.id, el.dataset.dir),
  'preview-install': previewInstall,
  'commit-preview': commitPreview,
  'cancel-preview': cancelPreview,
  'install-now': installNow,
  'reload-scripts': loadScripts,
  'new-script': newScriptModal,
  'run-script': (el) => runScriptModal(el.dataset.name),
  'delete-script': (el) => deleteScript(el.dataset.name),
  'reload-tasks': loadTasks,
  'show-task': (el) => showTask(el.dataset.id),
  'ex-send': explorerSend,
  'clear-console': () => { state.calls = []; $('#console-list').innerHTML = ''; $('#call-count').textContent = '0'; },
  'close-console': () => $('#console').classList.add('hidden'),
  'test-connection': testConnection,
  'setup-test': setupTest,
  'setup-save': setupSave,
  'copy-code': async (el) => {
    const pre = el.parentElement.querySelector('pre');
    await navigator.clipboard.writeText(pre.textContent);
    toast('Copied', 'ok', 1500);
  },
};

document.addEventListener('click', (e) => {
  const el = e.target.closest('[data-action]');
  if (!el || el.disabled) return;
  const fn = actions[el.dataset.action];
  if (fn) { e.preventDefault(); fn(el); }
});

/* ----------------------------------------------------------------- init */
async function init() {
  $$('#tabs button').forEach((b) => b.addEventListener('click', () => switchTab(b.dataset.tab)));
  $('#toggle-console').onclick = () => $('#console').classList.toggle('hidden');
  initExplorer();
  $$('#setup-form input[name=auth]').forEach((r) => r.addEventListener('change', setupAuthToggle));
  $('#setup-form').addEventListener('input', updateCurlExamples);
  $('#setup-form').addEventListener('submit', (e) => { e.preventDefault(); setupTest(); });

  let meta;
  try {
    meta = await api('GET', '/api/meta');
  } catch (err) {
    state.metaError = err.message;
    $('#fmg-info').textContent = `Not connected: ${err.message}`;
    toast(`${err.message}. Opening Setup.`, 'err', 10000);
    switchTab('setup');
    return;
  }
  state.meta = meta;
  const s = meta.status || {};
  $('#fmg-info').textContent = `${meta.host} · ${s.Hostname || ''} · ${s.Version || ''}`;
  $('#badges').innerHTML = `
    <span class="badge ${meta.mode}">${meta.mode === 'mock' ? 'Mock FMG' : 'Live'}</span>
    <span class="badge ${meta.read_only ? 'ro' : 'rw'}">${meta.read_only ? 'Read-only' : 'Read-write'}</span>
    <span class="badge ws" title="FortiManager workspace mode">Workspace: ${esc(meta.workspace_mode)}</span>
    <span class="badge ws" title="Authentication method">Auth: ${esc(meta.auth)}</span>`;
  $('#readonly-banner').classList.toggle('hidden', !meta.read_only);

  state.adom = meta.default_adom;
  const adoms = await guard(() => api('GET', '/api/adoms')) || [{ name: meta.default_adom }];
  const names = adoms.map((a) => a.name);
  if (!names.includes(state.adom)) names.unshift(state.adom);
  $('#adom-select').innerHTML = names.map((n) => `<option ${n === state.adom ? 'selected' : ''}>${esc(n)}</option>`).join('');
  $('#adom-select').onchange = (e) => {
    state.adom = e.target.value;
    state.loaded = {};
    state.devices = [];
    state.objects = null;
    state.selectedPkg = null;
    const active = ($('#tabs button.active') || {}).dataset;
    switchTab(active ? active.tab : 'inventory');
  };

  applyReadOnly();
  window.addEventListener('hashchange', () => {
    const name = location.hash.slice(1);
    const current = ($('#tabs button.active') || {}).dataset || {};
    if ($(`#tab-${name}`) && name !== current.tab) switchTab(name);
  });
  const initial = (location.hash || '#inventory').slice(1);
  switchTab($(`#tab-${initial}`) ? initial : 'inventory');
}

init();
