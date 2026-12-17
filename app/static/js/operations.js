import { api } from './api.js';
import { h, clear, toast, platformShort, tc } from './ui.js';
import { icon } from './icons.js';
import { deviceById, loadDevices } from './state.js';
import { closeDrawer } from './drawer.js';

// OPERATION DRAWER: the one place a multi-device operation is shown. A 40-device launch is not a toast:
// it is a list with a progress line, one result per device, and "Retry failed".
//
// An operation is { title, ids, task }. `task(id)` does the work for ONE device and resolves to
// { status, detail }. Operations fan out from the browser over the ordinary single-device endpoints,
// a few at a time, so progress is real and per-device. No protocol code is involved.
const CONCURRENCY = 6;

export const RESULT = {
  queued: ['Queued', 'grey'], running: ['Running', 'amber'], success: ['Success', 'green'], offline: ['Offline', 'red'],
  unsupported: ['Not supported', 'grey'], notpaired: ['Not paired', 'amber'], failed: ['Failed', 'red'], skipped: ['Skipped', 'grey'],
};
const RETRYABLE = new Set(['offline', 'failed', 'notpaired', 'skipped']);

// ---- helpers other modules use to build tasks ------------------------------------------------ //
export function classify(r) {
  if (r && r.ok) return { status: 'success', detail: r.message && !['OK', 'SUCCESS'].includes(r.message.toUpperCase()) ? tc(r.message) : '' };
  const code = (r && r.code) || 'UNKNOWN';
  const detail = tc((r && r.message) || '');
  if (['OFFLINE', 'DEVICE_OFFLINE', 'TIMEOUT', 'COMPANION_PORT_NOT_FOUND', 'CONNECTION_FAILED', 'REMOTE_TIMEOUT'].includes(code)) return { status: 'offline', detail };
  if (code.endsWith('UNSUPPORTED') || code === 'PROTOCOL_MISSING') return { status: 'unsupported', detail };
  if (['NOT_PAIRED', 'AUTH_FAILED', 'CREDENTIAL_MISSING', 'CREDENTIAL_INVALID'].includes(code)) return { status: 'notpaired', detail };
  return { status: 'failed', detail };
}

export async function sendCommand(id, command, params) {
  try {
    const data = await api.post('/command', { device_ids: [id], command, params: params || {} });
    return classify(data.results[0]);
  } catch (e) { return { status: 'failed', detail: e.message }; }
}

// A logical application ({name, apple_id, android_id}) resolves to each device's own identifier.
export function appTarget(app, device) {
  return device && device.provider === 'ANDROID_TV' ? app.android_id : (app.apple_id || app.bundle_id);
}
export const launchTask = (app) => async (id) => {
  const d = deviceById(id);
  if (!d) return { status: 'failed', detail: 'Device is no longer in the fleet' };
  const target = appTarget(app, d);
  if (!target) return { status: 'unsupported', detail: `${app.name} has no ${platformShort(d.provider)} mapping` };
  return sendCommand(id, 'launch_app', { bundle_id: target });
};
export const commandTask = (command, params) => (id) => sendCommand(id, command, params);
export const reconnectTask = () => async (id) => {
  try {
    const r = await api.post(`/devices/${id}/connection/reconnect`);
    return r.ok ? { status: 'success', detail: 'Connected' } : classify(r);
  } catch (e) { return e.data && e.data.code ? classify(e.data) : { status: 'failed', detail: e.message }; }
};

// ---- the drawer ------------------------------------------------------------------------------ //
let OP = null;

export function operationOpen() { return !!OP; }

export function closeOperation(keepLayout = false) {
  if (!OP) return;
  const o = OP; OP = null;
  o.abort = true;
  if (o.onClose) { try { o.onClose(); } catch (e) { console.error(e); } }
  document.removeEventListener('keydown', o.onKey);
  if (!keepLayout) document.body.classList.remove('drawer-on');
  o.el.classList.remove('open');
  setTimeout(() => o.el.remove(), 240);
}

// A drawer owned by another module (the provisioning operation) takes the same right-hand slot, so there is still
// only ever ONE right-hand surface. `o` = { el, onClose }.
export function mountSurface(o) {
  closeDrawer(true);
  if (OP) closeOperation(true);
  o.abort = false;
  o.onKey = (e) => { if (e.key === 'Escape' && !document.querySelector('.modal-back')) closeOperation(); };
  document.addEventListener('keydown', o.onKey);
  OP = o;
  document.getElementById('drawer-root').append(o.el);
  document.body.classList.add('drawer-on');
  requestAnimationFrame(() => requestAnimationFrame(() => o.el.classList.add('open')));
  return o;
}

export function runOperation({ title, sub = '', ids, task, onDone }) {
  closeDrawer(true);            // one right-hand surface at a time
  if (OP) closeOperation(true);
  const rows = new Map(ids.map((id) => [id, { id, status: 'queued', detail: '' }]));
  const o = { title, sub, ids, task, rows, running: false, abort: false, onDone };

  const count = h('div', { class: 'op-count' });
  const bar = h('div', { class: 'op-bar' }, h('i'));
  const tally = h('div', { class: 'op-tally' });
  const list = h('div', { class: 'op-list', role: 'table', 'aria-label': 'Per-device results' });
  const retry = h('button', { class: 'btn small', type: 'button', onclick: () => start(true) }, icon('refresh', 13), 'Retry failed');
  const stop = h('button', { class: 'btn small quiet', type: 'button', text: 'Stop', onclick: () => { o.abort = true; } });
  const el = h('aside', { class: 'drawer ops', role: 'dialog', 'aria-label': title },
    h('div', { class: 'drawer-head' },
      h('div', { style: { minWidth: 0, flex: 1 } }, h('h2', { text: title, title }), sub ? h('div', { class: 'sub', text: sub }) : null),
      h('button', { class: 'btn quiet icon', type: 'button', 'aria-label': 'Close', title: 'Close (Esc)', onclick: () => closeOperation(), }, icon('close', 15))),
    h('div', { class: 'op-top' }, count, bar, tally),
    h('div', { class: 'drawer-body op-body' },
      h('div', { class: 'op-row op-hd', role: 'row' }, h('span', { text: 'Device' }), h('span', { text: 'Result' })), list),
    h('div', { class: 'drawer-foot' }, retry, stop));
  o.el = el; o.onKey = (e) => { if (e.key === 'Escape' && !document.querySelector('.modal-back')) closeOperation(); };
  document.addEventListener('keydown', o.onKey);
  OP = o;

  const els = new Map();
  for (const id of ids) {
    const d = deviceById(id);
    const row = h('div', { class: 'op-row', role: 'row' },
      h('span', { class: 'op-name', text: d ? d.room_name : `Device ${id}`, title: d ? `${d.room_name} · ${d.ip}` : '' }),
      h('span', { class: 'op-res' }, h('span', { class: 'dot grey' }), h('span', { class: 'op-word', text: 'Queued' }), h('span', { class: 'op-detail' })));
    els.set(id, row); list.append(row);
  }

  function paint(id) {
    const r = rows.get(id), row = els.get(id);
    const [word, color] = RESULT[r.status];
    row.querySelector('.dot').className = `dot ${color}`;
    const w = row.querySelector('.op-word'); w.textContent = word; w.className = `op-word ${color}`;
    const dt = row.querySelector('.op-detail'); dt.textContent = r.detail || ''; dt.title = r.detail || '';
    row.classList.toggle('bad', ['offline', 'failed', 'notpaired'].includes(r.status));
  }
  function summary() {
    const all = [...rows.values()];
    const done = all.filter((r) => !['queued', 'running'].includes(r.status)).length;
    const n = (s) => all.filter((r) => r.status === s).length;
    count.replaceChildren(h('b', { text: String(done) }), ` / ${all.length} complete`);
    bar.firstChild.style.width = `${all.length ? (done / all.length) * 100 : 0}%`;
    clear(tally);
    [['success', 'Success'], ['offline', 'Offline'], ['notpaired', 'Not paired'], ['unsupported', 'Not supported'], ['failed', 'Failed'], ['skipped', 'Skipped']]
      .forEach(([k, l]) => { if (n(k)) tally.append(h('span', { class: `op-t ${RESULT[k][1]}` }, h('b', { text: String(n(k)) }), ` ${l.toLowerCase()}`)); });
    const failed = all.filter((r) => RETRYABLE.has(r.status)).length;
    retry.hidden = o.running || !failed;
    retry.lastChild.textContent = `Retry failed (${failed})`;
    stop.hidden = !o.running;
    return { done, total: all.length, ok: n('success') };
  }

  async function start(onlyFailed) {
    if (o.running) return;
    const todo = ids.filter((id) => !onlyFailed || RETRYABLE.has(rows.get(id).status));
    if (!todo.length) return;
    o.running = true; o.abort = false;
    todo.forEach((id) => { Object.assign(rows.get(id), { status: 'queued', detail: '' }); paint(id); });
    summary();
    const queue = [...todo];
    async function worker() {
      while (queue.length) {
        const id = queue.shift();
        if (o.abort) { Object.assign(rows.get(id), { status: 'skipped', detail: 'Stopped before this device' }); paint(id); summary(); continue; }
        rows.get(id).status = 'running'; paint(id);
        let res;
        try { res = await task(id); } catch (e) { res = { status: 'failed', detail: e.message || 'Unexpected error' }; }
        Object.assign(rows.get(id), { status: res.status, detail: res.detail || '' });
        paint(id); summary();
      }
    }
    await Promise.all(Array.from({ length: Math.min(CONCURRENCY, todo.length) }, worker));
    o.running = false;
    const s = summary();
    if (OP !== o) toast(`${title}: ${s.ok} of ${s.total} succeeded`, s.ok === s.total ? 'ok' : 'warn', 5200);   // closed while running
    loadDevices().catch(() => {});      // statuses may have changed (offline, paired)
    if (o.onDone) o.onDone(s);
  }

  document.getElementById('drawer-root').append(el);
  document.body.classList.add('drawer-on');
  requestAnimationFrame(() => requestAnimationFrame(() => el.classList.add('open')));
  summary();
  start(false);
  return o;
}
