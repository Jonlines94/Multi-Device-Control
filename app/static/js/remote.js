import { api } from './api.js';
import { h, toast, renderResults, clear, tc } from './ui.js';
import { icon } from './icons.js';
import { state, roomName, deviceById, hasCap, keysOf } from './state.js';
import { connBadge, timingLine } from './conn.js';

// The remote (one UI for every platform; the SERVER decides how each generic key is sent).
//
// ONE Apple TV selected  -> FAST path: POST /api/remote/{id}/{key}. The server keeps a live
//   connection to that Apple TV, so a press is just "send the key" (no discovery, no reconnect,
//   no database access). Presses are queued per device in the order they were made, and the
//   buttons are never disabled: hammering RIGHT works like a physical remote.
// SEVERAL selected       -> POST /api/command: the same key to all of them at once, with a
//   SUCCESS/FAILED line per Apple TV.
// 0.22.0: the Google TV media, volume and channel keys use the same fast path (a press is just "send the key").
const FAST = new Set(['up', 'down', 'left', 'right', 'select', 'back', 'menu', 'home', 'play_pause',
  'volume_up', 'volume_down', 'mute', 'rewind', 'fast_forward', 'next', 'previous', 'stop', 'channel_up', 'channel_down',
  'settings', 'guide', 'tv_info', 'captions', 'input', 'power']);
const HAS_ACTION = new Set(['up', 'down', 'left', 'right', 'select', 'back', 'menu', 'home', 'volume_up', 'volume_down',
  'channel_up', 'channel_down', 'rewind', 'fast_forward']);
const NAMES = { tv_info: 'Info', play_pause: 'Play / pause', fast_forward: 'Fast forward', volume_up: 'Volume up',
  volume_down: 'Volume down', channel_up: 'Channel up', channel_down: 'Channel down', mute: 'Mute' };
const MAX_QUEUE = 12;          // presses waiting behind a slow/offline Apple TV
const WARM_LIMIT = 6;          // pre-connect at most this many Apple TVs when the remote opens

// fanOut (Screen Wall remote, 0.20.0): a navigation key for SEVERAL devices goes down each device's own fast path at
// the same time (live connection, presses kept in order per device) instead of one combined command.
export function createRemote({ getTargets, autoCheckPower = false, showHeader = false, fanOut = false }) {
  const resultsEl = h('div', { class: 'results hidden' });
  const metaEl = h('div', { class: 'remote-meta', text: '' });
  const connEl = h('div', { class: 'remote-conn' });
  let powerSupported = null;  // null = unknown, true/false after a check
  let shortcuts = false;
  let destroyed = false;
  let pressType = 'single_tap';
  const states = {};          // device id -> last known connection state
  const lat = {};             // device id -> last known command latency (ms)
  const inflight = new Map(); // device id -> presses queued or running
  const chains = new Map();   // device id -> promise chain (keeps presses in order)
  let lastToast = 0;
  const lbl = (c) => { if (NAMES[c]) return NAMES[c]; const t = c.replace(/_/g, ' '); return t[0].toUpperCase() + t.slice(1); };
  const dev = () => !!(state.status && state.status.dev_mode);

  // ---------------------------------------------------------------- indicator ----
  function summary() {
    const ids = getTargets();
    if (!ids.length) return null;
    const pending = ids.some((i) => (inflight.get(i) || 0) > 0);
    if (ids.length === 1) {
      let st = states[ids[0]] || 'DISCONNECTED';
      if (pending && st !== 'CONNECTED') st = st === 'FAILED' || st === 'DISCONNECTED' ? 'RECONNECTING' : st;
      const b1 = connBadge(st);
      if (st === 'CONNECTED' && lat[ids[0]] != null) b1.append(h('span', { class: 'lat', text: ` · ${lat[ids[0]]} ms` }));
      return b1;
    }
    const up = ids.filter((i) => states[i] === 'CONNECTED').length;
    const bad = ids.filter((i) => states[i] === 'FAILED').length;
    const stName = up === ids.length ? 'CONNECTED' : bad ? 'FAILED' : up ? 'CONNECTING' : 'DISCONNECTED';
    const b = connBadge(stName);
    b.append(h('span', { class: 'lat', text: ` · ${up} / ${ids.length}` }));
    return b;
  }
  function drawConn() {
    clear(connEl);
    const b = summary();
    if (b) connEl.append(b);
  }
  async function pollStates() {
    const ids = getTargets();
    if (destroyed || !ids.length) { drawConn(); return; }
    try {
      const d = await api.get(`/connections?ids=${ids.join(',')}`);
      for (const [k, v] of Object.entries(d.connections)) { states[Number(k)] = v.state; const l = v.last_latency_ms ?? v.average_latency_ms; if (l != null) lat[Number(k)] = l; }
    } catch (e) { /* server briefly unreachable: leave the last state */ }
    drawConn();
  }
  // Open the connection as soon as the remote is shown, so the first press is already fast.
  async function warm() {
    const ids = getTargets();
    if (!ids.length || ids.length > WARM_LIMIT) { drawConn(); return; }
    await pollStates();
    await Promise.allSettled(ids.filter((i) => states[i] !== 'CONNECTED').map(async (i) => {
      states[i] = 'CONNECTING'; drawConn();
      try {
        const r = await api.post(`/devices/${i}/connection/connect`);
        states[i] = r.connection.state;
      } catch (e) { states[i] = (e.data && e.data.connection && e.data.connection.state) || 'FAILED'; }
      drawConn();
    }));
  }

  // ---------------------------------------------------------------- sending -----
  const buttons = [];
  function key(label, cmd, cls, extra = {}) {
    const b = h('button', { class: cls, type: 'button', 'data-cmd': cmd, onclick: () => send(cmd), ...extra }, ...(Array.isArray(label) ? label : [label]));
    buttons.push(b);
    return b;
  }

  function enqueue(id, fn) {
    const prev = chains.get(id) || Promise.resolve();
    const run = prev.then(fn, fn);
    chains.set(id, run.catch(() => {}));
    return run;
  }

  async function sendFast(id, cmd, action) {
    if ((inflight.get(id) || 0) >= MAX_QUEUE) { toast('Too many presses waiting – the device is not responding', 'warn'); return null; }
    inflight.set(id, (inflight.get(id) || 0) + 1);
    drawConn();
    const label = lbl(cmd);
    return enqueue(id, async () => {
      const t0 = performance.now();
      let data;
      try {
        data = await api.post(`/remote/${id}/${cmd}`, action && action !== 'single_tap' ? { action } : {});
      } catch (e) {
        data = e.data || { ok: false, message: e.message, connection: 'FAILED' };
        data.ok = false;
        data.message = data.message || e.message;
      } finally {
        inflight.set(id, Math.max(0, (inflight.get(id) || 1) - 1));
      }
      const rtt = Math.round(performance.now() - t0);
      if (data.connection) states[id] = data.connection;
      if (data.ok && data.latency_ms != null) lat[id] = data.latency_ms;
      drawConn();
      if (data.ok) {
        const t = data.timing || {};
        metaEl.textContent = `${label} · ${data.latency_ms ?? '?'} ms${t.connection === 'new' ? ' · reconnected' : ''}`;
        metaEl.className = 'remote-meta';
        if (dev()) {
          metaEl.textContent += `  |  ${timingLine(t)}  |  browser round trip ${rtt} ms`;
          console.debug('[remote]', cmd, data.action, { rtt, ...t });
        }
      } else {
        metaEl.textContent = `${label} failed – ${data.message}`;
        metaEl.className = 'remote-meta bad';
        if (Date.now() - lastToast > 3000) { lastToast = Date.now(); toast(`${label}: ${data.message}`, 'error'); }
        if (dev()) console.debug('[remote]', cmd, 'FAILED', data, { rtt });
      }
      return data;
    });
  }

  async function sendMany(ids, cmd, action) {
    metaEl.textContent = `${lbl(cmd)} → ${ids.length} devices…`;
    const params = action && action !== 'single_tap' ? { action } : {};
    try {
      const data = await api.post('/command', { device_ids: ids, command: cmd, params });
      renderResults(resultsEl, data.results, { title: lbl(cmd), nameOf: (r) => roomName(r.device_id) || r.name });
      resultsEl.classList.remove('hidden');
      const s = data.summary;
      metaEl.textContent = `${lbl(cmd)}: ${s.succeeded} / ${s.total} succeeded`;
      metaEl.className = 'remote-meta';
      pollStates();
      return data;
    } catch (e) {
      metaEl.textContent = e.message;
      toast(e.message, 'error');
      return null;
    }
  }

  async function send(cmd) {
    const ids = getTargets();
    if (!ids.length) { toast('Select a device first', 'warn'); return null; }
    let action = pressType;
    if (!HAS_ACTION.has(cmd)) action = 'single_tap';
    if (action !== 'single_tap') { pressType = 'single_tap'; typeSel.value = 'single_tap'; }   // one-shot: never stays armed
    if (ids.length === 1 && FAST.has(cmd)) return sendFast(ids[0], cmd, action);
    if (fanOut && FAST.has(cmd)) {
      const all = await Promise.all(ids.map((id) => sendFast(id, cmd, action)));
      const okN = all.filter((r) => r && r.ok).length;
      metaEl.textContent = `${lbl(cmd)} → ${okN} of ${ids.length} devices`;
      metaEl.className = okN === ids.length ? 'remote-meta' : 'remote-meta bad';
      return all;
    }
    return sendMany(ids, cmd, action);
  }

  // Non-key actions (power, capability check) are real one-off commands: guard against a double click.
  let busyOnce = false;
  async function once(fn) {
    if (busyOnce) return;
    busyOnce = true;
    try { return await fn(); } finally { busyOnce = false; }
  }
  const powerOn = h('button', { class: 'btn', type: 'button', disabled: true, text: 'Power on', onclick: () => once(() => send('power_on')) });
  const powerOff = h('button', { class: 'btn', type: 'button', disabled: true, text: 'Power off', onclick: () => once(() => send('power_off')) });
  const powerNote = h('div', { class: 'remote-meta', text: 'Power buttons enable once the device reports support' });
  const checkBtn = h('button', { class: 'btn quiet small', type: 'button', text: 'Check power support', onclick: () => once(checkPower) });

  // What the selected devices can do: a key or action is enabled only when EVERY selected device supports it.
  function targetDevices() { return getTargets().map(deviceById).filter(Boolean); }
  function applyCaps() {
    const ds = targetDevices();
    for (const b of buttons) {
      const cmd = b.getAttribute('data-cmd');
      const ok = !ds.length || ds.every((d) => keysOf(d).includes(cmd.toUpperCase()));
      b.classList.toggle('unsupported', !ok);
      b.setAttribute('aria-disabled', String(!ok));
      b.title = ok ? '' : 'Not supported on the selected device';
    }
    // a row of keys none of the chosen devices has is hidden rather than shown greyed out
    for (const row of [volRow, moreBox]) row.classList.toggle('hidden', !!ds.length && ![...row.querySelectorAll('[data-cmd]')].some((b) => b.getAttribute('aria-disabled') !== 'true'));
    const powerOk = !ds.length || ds.every((d) => hasCap(d, 'POWER_CONTROL'));
    powerBox.classList.toggle('hidden', !powerOk);
    // Google TV power is a plain key (wake / sleep): nothing to check first
    if (ds.length && ds.every((d) => d.provider === 'ANDROID_TV') && powerSupported === null) { powerSupported = true; applyPower(); }
    const gtv = ds.filter((d) => d.provider === 'ANDROID_TV');
    const standby = gtv.filter((d) => d.power_state === 'STANDBY').length;
    capsNote.textContent = standby ? `${standby} Google TV${standby === 1 ? ' is' : 's are'} in standby - Power on wakes ${standby === 1 ? 'it' : 'them'}.` : '';
    const vol = gtv.length === 1 && gtv[0].volume ? gtv[0].volume : null;
    volNote.textContent = vol ? (vol.muted ? 'Muted' : `Volume ${vol.level}${vol.max ? ` / ${vol.max}` : ''}`) : '';
  }

  function applyPower() {
    const on = powerSupported === true;
    powerOn.disabled = !on; powerOff.disabled = !on;
    powerNote.textContent = powerSupported === null
      ? 'Power buttons enable once the device reports support'
      : on ? 'Power control supported' : 'Power control is not supported by this device';
  }

  async function checkPower() {
    const ids = getTargets();
    if (!ids.length) { toast('Select a device first', 'warn'); return; }
    powerNote.textContent = 'Checking…';
    try {
      const data = await api.post('/command', { device_ids: ids, command: 'capabilities' });
      const reachable = data.results.filter((r) => r.ok);
      if (!reachable.length) { powerSupported = null; powerNote.textContent = data.results[0] ? data.results[0].message : 'Could not check'; return; }
      const yes = reachable.filter((r) => r.data && r.data.power_supported).length;
      powerSupported = yes === reachable.length;
      applyPower();
      if (reachable.length > 1) powerNote.textContent = `${yes} of ${reachable.length} support power control`;
    } catch (e) { powerNote.textContent = e.message; }
  }

  const capsNote = h('div', { class: 'remote-meta faint' });
  // 0.22.0: volume and the rest of a Google TV remote (each key only enables where the chosen devices have it)
  const volNote = h('span', { class: 'rvol-note faint' });
  const volRow = h('div', { class: 'rkeys rvol' },
    key('Vol −', 'volume_down', 'rkey', { 'aria-label': 'Volume down' }),
    key('Mute', 'mute', 'rkey', { 'aria-label': 'Mute' }),
    key('Vol +', 'volume_up', 'rkey', { 'aria-label': 'Volume up' }));
  const small = (label, cmd, aria) => key(label, cmd, 'btn small rmore-k', { 'aria-label': aria || label });
  const moreBox = h('details', { class: 'rmore' }, h('summary', null, 'More keys ', volNote),
    h('div', { class: 'rmore-grid' },
      small('⏮', 'previous', 'Previous'), small('⏪', 'rewind', 'Rewind'), small('⏹', 'stop', 'Stop'), small('⏩', 'fast_forward', 'Fast forward'), small('⏭', 'next', 'Next'),
      small('CH +', 'channel_up', 'Channel up'), small('CH −', 'channel_down', 'Channel down'), small('Guide', 'guide'), small('Info', 'tv_info'), small('Subtitles', 'captions', 'Subtitles / captions'),
      small('Settings', 'settings'), small('Input', 'input', 'TV input'), small('Menu', 'menu'), small('Power', 'power', 'Power (toggle)')));
  const typeSel = h('select', { 'aria-label': 'Press type', onchange: (e) => { pressType = e.target.value; } },
    h('option', { value: 'single_tap', text: 'Single tap' }), h('option', { value: 'double_tap', text: 'Double tap' }), h('option', { value: 'hold', text: 'Hold' }));
  const powerBox = h('div', { class: 'power-box' }, h('div', { class: 'remote-row' }, powerOn, powerOff), powerNote, checkBtn);
  const shortcutBox = h('input', { type: 'checkbox', title: 'Click the remote, then use the arrow keys', onchange: (e) => { shortcuts = e.target.checked; if (shortcuts) setTimeout(() => el.focus(), 0); } });
  // 0.10.0: keys reach a device ONLY while the remote itself has keyboard focus (and "Keyboard" is on).
  // Typing in a search box, a form or the command palette can never press a button on a TV.
  // Escape is never mapped: it closes drawers and dialogs.
  const KEYMAP = { ArrowUp: 'up', ArrowDown: 'down', ArrowLeft: 'left', ArrowRight: 'right', Enter: 'select', Backspace: 'back', h: 'home', ' ': 'play_pause',
    '+': 'volume_up', '=': 'volume_up', '-': 'volume_down', m: 'mute' };
  const onKey = (e) => {
    if (!shortcuts || !el.isConnected) return;
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    const a = document.activeElement;
    if (!a || !(a === el || el.contains(a))) return;                       // the remote must be focused
    if (document.querySelector('.modal-back, .palette-back')) return;       // a dialog or the palette is open
    const t = e.target;
    if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT' || t.isContentEditable)) return;
    if (t && t.tagName === 'BUTTON' && (e.key === 'Enter' || e.key === ' ')) return;   // let the focused button do its own click
    const cmd = KEYMAP[e.key];
    if (cmd) { e.preventDefault(); send(cmd); }   // key repeat is fine: every press is queued in order
  };
  document.addEventListener('keydown', onKey);

  // ---- header: which device(s) this remote is talking to ----
  const headEl = h('div', { class: 'rc-head' });
  function drawHeader() {
    clear(headEl);
    if (!showHeader) return;
    const ds = targetDevices();
    if (!ds.length) { headEl.append(h('div', { class: 'rc-name faint', text: 'No device selected' })); return; }
    if (ds.length === 1) headEl.append(h('div', { class: 'rc-name', text: ds[0].room_name }), h('div', { class: 'rc-model', text: ds[0].model || (ds[0].provider === 'ANDROID_TV' ? 'Google TV / Android TV' : 'Apple TV') }));
    else headEl.append(h('div', { class: 'rc-name', text: `${ds.length} devices` }), h('div', { class: 'rc-model', text: 'Every key goes to all of them at once' }));
  }

  const el = h('div', { class: 'remote', tabindex: 0, 'aria-label': 'Remote control' },
    headEl,
    connEl,
    h('div', { class: 'dpad' },
      key(icon('up', 22), 'up', 'k up', { 'aria-label': 'Up' }),
      key(icon('left', 22), 'left', 'k left', { 'aria-label': 'Left' }),
      key('OK', 'select', 'k ok', { 'aria-label': 'Select' }),
      key(icon('right', 22), 'right', 'k right', { 'aria-label': 'Right' }),
      key(icon('down', 22), 'down', 'k down', { 'aria-label': 'Down' })),
    h('div', { class: 'rkeys' },
      key([icon('back', 15), 'Back'], 'back', 'rkey'),
      key([icon('home', 15), 'Home'], 'home', 'rkey'),
      key([icon('playpause', 15), 'Play'], 'play_pause', 'rkey', { title: 'Play / pause' })),
    volRow,
    moreBox,
    capsNote,
    powerBox,
    h('div', { class: 'remote-opts' },
      h('label', { class: 'press-type' }, h('span', { text: 'Next press' }), typeSel),
      h('label', { class: 'check dim', style: { gap: '7px' }, title: 'Click the remote, then use the arrow keys. Esc is never sent.' }, shortcutBox, 'Keyboard')),
    metaEl,
  );
  const root = h('div', null, el, resultsEl);
  const timer = setInterval(() => { if (!el.isConnected && !destroyed) { destroy(); return; } pollStates(); }, 2000);
  setTimeout(() => { warm(); if (autoCheckPower) checkPower(); }, 0);
  drawConn();
  applyCaps();
  drawHeader();

  function destroy() {
    destroyed = true;
    clearInterval(timer);
    document.removeEventListener('keydown', onKey);
  }
  return {
    el: root, send, checkPower,
    retarget() { clear(resultsEl); resultsEl.classList.add('hidden'); applyCaps(); drawHeader(); warm(); },
    redrawHeader: drawHeader,
    resetPower() { powerSupported = null; applyPower(); },
    clearResults() { clear(resultsEl); resultsEl.classList.add('hidden'); metaEl.textContent = ''; },
    destroy,
  };
}
