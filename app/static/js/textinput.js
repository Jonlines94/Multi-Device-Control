import { api } from './api.js';
import { h, clear, toast } from './ui.js';
import { deviceById, loadDevices } from './state.js';
import { openPairModal } from './pairing.js';

// KEYBOARD for ONE device: type, send, paste, Live Keyboard.
//   * Apple TV   reports text-field focus (ACTIVE / NOT ACTIVE / UNKNOWN); the panel polls it while visible.
//   * Google TV  reports 'text field active' only when the TV sent a text-field request; otherwise the status is unknown. Unknown is
//                 informational and never blocks sending.
//   * The clipboard is read only as the direct result of an operator action (Ctrl+V in the Live Keyboard, the browser's own paste
//     into the text box, or the PASTE TO DEVICE button). It is never polled, watched or kept.
//   * Ctrl+V is never forwarded to the TV, and nothing here listens outside the Live Keyboard surface.
//   * One device only. Sensitive text is sent and dropped.
const POLL_MS = 2500;
const LIVE_POLL_MS = 700;           // while the Live Keyboard is armed the TV's text-field state is re-read quickly
const TYPE_BUFFER_MS = 50;             // printable keys are batched this briefly; the device session is already open
const TOO_LARGE = 'Clipboard text is too large to send.';
const NAV = { ArrowUp: 'up', ArrowDown: 'down', ArrowLeft: 'left', ArrowRight: 'right' };

export function createTextPanel({ getTargets }) {
  let sensitive = false;
  let live = false;
  let chain = Promise.resolve();         // sends happen strictly in the order they were made
  let pending = null;                    // clipboard text waiting for PASTE confirmation (direct paste only)
  let pendingTimer = null;
  let typedBuf = '';
  let typedTimer = null;
  let typedTarget = null;
  let backspaces = 0;
  let bsTarget = null;
  let bsTimer = null;
  let st = null;                         // last /text/{id}/status for the current target
  let stFor = null;
  let pollTimer = null;
  let destroyed = false;

  const targetEl = h('div', { class: 'tx-target' });
  const statusEl = h('div', { class: 'tx-status' });
  const blockEl = h('div', { class: 'tx-block hidden' });
  const input = h('input', { type: 'text', class: 'tx-input', placeholder: 'Type or paste text here', autocomplete: 'off', spellcheck: false, maxLength: 500, 'aria-label': 'Text to send' });
  const sensBox = h('input', { type: 'checkbox', onchange: (e) => { sensitive = e.target.checked; input.type = sensitive ? 'password' : 'text'; if (sensitive) hideConfirm(); } });
  const sendBtn = h('button', { class: 'btn small primary', type: 'button', text: 'Send', onclick: () => sendTextBox() });
  const pasteBtn = h('button', { class: 'btn small', type: 'button', text: 'Paste to device', onclick: () => pasteToDevice() });
  const clearBtn = h('button', { class: 'btn small quiet', type: 'button', text: 'Clear TV field', onclick: () => clearField() });
  const liveBtn = h('button', { class: 'btn small', type: 'button', text: 'Enable live keyboard', onclick: () => setLive(true) });
  const noteEl = h('div', { class: 'tx-note' });
  const liveBox = h('div', { class: 'tx-live hidden', tabindex: 0, role: 'textbox', 'aria-label': 'Live keyboard. Typing is sent to the selected device. Press Escape to stop.' });
  const confirmEl = h('div', { class: 'tx-confirm hidden' });
  const resultEl = h('div', { class: 'tx-result hidden', role: 'status' });

  const controls = h('div', { class: 'tx-controls' },
    h('div', { class: 'tx-row' }, input, sendBtn),
    h('div', { class: 'tx-row wrap' }, pasteBtn, clearBtn),
    liveBtn,
    h('label', { class: 'check dim', style: { gap: '7px' } }, sensBox, 'Sensitive input'),
    noteEl);
  const el = h('div', { class: 'tx' }, h('h3', { text: 'Keyboard' }), targetEl, statusEl, blockEl, controls, liveBox, confirmEl, resultEl);

  input.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); sendTextBox(); } });   // Enter sends the box; it is never Enter on the TV

  function target() {
    const ids = getTargets();
    if (ids.length !== 1) return null;
    const d = deviceById(ids[0]);
    return d ? { id: d.id, ip: d.ip, name: d.room_name, provider: d.provider, model: d.model || (d.provider === 'ANDROID_TV' ? 'Google TV' : 'Apple TV') } : null;
  }
  const droid = (t) => !!t && t.provider === 'ANDROID_TV';
  const sameTarget = (t) => !!t && st && stFor === `${t.id}|${t.ip}`;

  function show(kind, ...lines) {
    clear(resultEl);
    resultEl.className = `tx-result ${kind}`;
    lines.filter(Boolean).forEach((l, i) => resultEl.append(h('div', { class: i === 0 ? 'tx-res-head' : 'tx-res-line', text: l })));
  }
  function hideConfirm() { pending = null; clearTimeout(pendingTimer); clear(confirmEl); confirmEl.classList.add('hidden'); }

  // ---------------------------------------------------------------- status (readiness + Apple focus) ----
  async function loadStatus() {
    const t = target();
    if (!t) { st = null; stFor = null; paint(); return; }
    try {
      const s = await api.get(`/text/${t.id}/status`);
      const now = target();
      if (!now || now.id !== t.id) return;                       // the selection moved on while this was in flight
      st = s; stFor = `${t.id}|${t.ip}`;
    } catch (e) { st = null; stFor = null; }
    paint();
    if (live) paintLive();
  }
  function schedulePoll() {
    clearTimeout(pollTimer);
    if (destroyed) return;
    pollTimer = setTimeout(async () => {
      if (destroyed) return;
      if (!el.isConnected) { schedulePoll(); return; }
      const t = target();
      if (t && !document.hidden) await loadStatus();   // Google TV: a local read of the live session, no traffic to the TV
      schedulePoll();
    }, live ? LIVE_POLL_MS : POLL_MS);
  }

  let shownFor = null;
  function paint() {
    const t = target();
    const key = t ? `${t.id}|${t.ip}` : null;
    if (key !== shownFor) { shownFor = key; resultEl.classList.add('hidden'); hideConfirm(); }       // a result belongs to the device it was for
    const many = getTargets().length > 1;
    clear(targetEl); clear(statusEl); clear(blockEl);
    if (!t) {
      targetEl.append(h('div', { class: 'faint', text: many ? 'Select one device. Text is never sent to several devices.' : 'Select a device to use the keyboard.' }));
      controls.classList.add('hidden'); blockEl.classList.add('hidden');
      if (live) setLive(false);
      return;
    }
    targetEl.append(h('div', { class: 'tx-k', text: 'Target' }), h('div', { class: 'tx-name', text: t.name }), h('div', { class: 'tx-sub', text: `${t.model} · ${t.ip}` }));
    const s = sameTarget(t) ? st : null;
    const blocked = s && s.readiness === 'BLOCKED';
    controls.classList.toggle('hidden', !!blocked);
    blockEl.classList.toggle('hidden', !blocked);
    if (blocked) {
      if (live) setLive(false);
      if (s.blocker === 'PAIRING') {
        statusEl.append(dot('amber'), 'Pair device to use keyboard');
        blockEl.append(h('div', { class: 'tx-sub', text: 'PAIR DEVICE TO USE KEYBOARD' }),
          h('button', { class: 'btn small primary', type: 'button', text: 'Pair device', onclick: () => pairNow(t) }));
      } else {
        statusEl.append(dot('amber'), s.reason || 'Not ready');
        blockEl.append(h('div', { class: 'tx-sub', text: s.reason || '' }));
      }
      return;
    }
    if (droid(t)) {
      if (!s) statusEl.append(dot('grey'), 'Checking…');
      else if (s.via === 'adb') { statusEl.append(dot('green'), 'Typing over ADB'); noteEl.textContent = 'Types into whatever text box is open on the TV.'; }
      else if (s.ime_ready) { statusEl.append(dot('green'), 'Text field ready'); noteEl.textContent = ''; }
      else { statusEl.append(dot('amber'), 'Waiting for text field');
             noteEl.textContent = 'Open a text field on the TV. Typing starts as soon as it appears.'; }
    } else {
      const f = s ? s.focus : 'UNKNOWN';
      if (f === 'ACTIVE') statusEl.append(dot('green'), 'Text field active');
      else if (f === 'NOT ACTIVE') statusEl.append(dot('hollow'), 'No text field active');
      else statusEl.append(dot('grey'), 'Text field state unknown');
      noteEl.textContent = f === 'NOT ACTIVE' ? 'Open a text field on the Apple TV.' : '';
    }
    clearBtn.classList.toggle('hidden', droid(t) && !(s && s.via === 'adb'));
    if (pending && pending.id !== t.id) hideConfirm();           // the device changed: the waiting paste is dropped
  }
  const dot = (c) => h('span', { class: `dot ${c}` });

  function pairNow(t) {
    openPairModal({ name: t.name, ip: t.ip, provider: t.provider, onPaired: async () => { await loadDevices(); await loadStatus(); } });
  }

  // ---------------------------------------------------------------- the single send path ----
  function send(t, text, source) {
    const sens = sensitive;
    const run = async () => {
      let out;
      try {
        out = await api.post('/text/send', { device_id: t.id, expected_ip: t.ip, text, sensitive: sens, source });
      } catch (e) { out = e.data || { ok: false, message: e.message, code: e.code }; }
      text = null;                                             // the payload is dropped as soon as the send ends
      report(t, out, sens);
    };
    chain = chain.then(run, run);
    return chain;
  }

  function report(t, out, sens) {
    if (out.ok) {
      const queued = out.state === 'COMMAND_QUEUED';            // Google TV: the protocol cannot confirm the text; only the screen can
      const kind = sens ? (queued ? 'SENSITIVE TEXT COMMAND SENT' : 'SENSITIVE TEXT SENT')
        : (queued ? (out.message || 'TEXT COMMAND SENT') : (out.source === 'typed' ? 'TEXT SENT' : (out.message || 'TEXT SENT')));
      show('ok', kind, `${t.name} · ${out.characters} characters · ${out.duration_ms} ms`,
        out.readback === 'MISMATCH' ? 'The field did not change as expected. Check the TV.' : (queued ? 'The TV cannot confirm this. Check the screen.' : null));
    } else if (['NEEDS_PAIRING', 'NOT_PAIRED', 'CREDENTIAL_MISSING', 'CREDENTIAL_INVALID', 'PAIRING_FAILED'].includes(out.code)) {
      loadStatus();
      show('warn', 'PAIR DEVICE TO USE KEYBOARD');
    } else {
      show('bad', out.code === 'NO_FIELD' ? 'NO TEXT FIELD ACTIVE' : 'NOT SENT', out.message || 'Failed', sens ? 'Sensitive text was discarded. Copy and paste again.' : null);
      if (out.code === 'NO_FIELD') loadStatus();
    }
  }

  function guard() {
    const t = target();
    if (!t) { toast('Select one device first.', 'warn'); return null; }
    return t;
  }
  const tooBig = (text) => text.length > 5000;                  // the server applies the exact per-device limit

  async function sendTextBox() {
    const t = guard(); if (!t) return;
    const text = input.value;
    if (!text.trim()) return;
    await send(t, text, 'textbox');
    if (sensitive || resultEl.classList.contains('ok')) input.value = '';     // sensitive text never stays behind
  }

  async function pasteToDevice() {
    const t = guard(); if (!t) return;
    let text;
    try { text = await navigator.clipboard.readText(); }       // runs only because the operator pressed this button
    catch (e) { show('bad', 'CLIPBOARD NOT READABLE', 'The browser did not allow clipboard access. Use Ctrl+V in the Live Keyboard instead.'); return; }
    if (!text || !text.trim()) { show('warn', 'CLIPBOARD EMPTY'); return; }
    if (tooBig(text)) { show('bad', 'NOT SENT', TOO_LARGE); return; }
    pending = { id: t.id, t, text };
    clear(confirmEl);
    const n = text.length;
    confirmEl.append(
      h('div', { class: 'tx-res-head', text: sensitive ? `Paste ${n} sensitive characters to:` : `Paste ${n} characters to:` }),
      h('div', { class: 'tx-name', text: t.name }), h('div', { class: 'tx-sub', text: `${t.model} · ${t.ip}` }),
      sensitive ? null : h('div', { class: 'tx-preview', text: text.length > 120 ? text.slice(0, 120) + '…' : text }),
      h('div', { class: 'tx-row' },
        h('button', { class: 'btn small primary', type: 'button', text: 'Paste', onclick: async () => { const p = pending; hideConfirm(); if (p) await send(p.t, p.text, 'direct_paste'); } }),
        h('button', { class: 'btn small quiet', type: 'button', text: 'Cancel', onclick: hideConfirm })));
    confirmEl.classList.remove('hidden');
    clearTimeout(pendingTimer);
    pendingTimer = setTimeout(hideConfirm, 30000);            // an unconfirmed clipboard copy is not kept around
    text = null;
  }

  async function clearField() {
    const t = target(); if (!t) return;
    if (droid(t) && !(st && sameTarget(t) && st.via === 'adb')) return;   // Google TV: only when it types over ADB (0.27.12 - the guard blocked it)
    try {
      await api.post('/text/clear', { device_id: t.id, expected_ip: t.ip });
      show('ok', 'TV FIELD CLEARED', t.name);
    } catch (e) { show('bad', e.data && e.data.code === 'NO_FIELD' ? 'NO TEXT FIELD ACTIVE' : 'NOT CLEARED', e.message); }
    loadStatus();
  }

  // ---------------------------------------------------------------- Live Keyboard ----
  // The ONLY place Ctrl+V and typing are handled, and only while this surface has focus.
  //   printable -> provider text input   Ctrl+V -> clipboard text   Backspace -> provider delete
  //   Enter -> SELECT   arrows -> remote navigation   Escape -> stop
  function setLive(on) {
    const t = target();
    live = on && !!t;
    liveBox.classList.toggle('hidden', !live);
    liveBtn.classList.toggle('hidden', live);
    if (live) { paintLive(); setTimeout(() => liveBox.focus(), 0); } else { flushAll(); }
  }
  function paintLive() {
    const t = target();
    clear(liveBox);
    if (!t) return;
    const active = document.activeElement === liveBox;
    liveBox.classList.toggle('on', active);
    liveBox.append(
      h('div', { class: 'tx-live-head' }, h('span', { text: 'LIVE KEYBOARD' }), h('span', { class: active ? 'tx-on' : 'tx-off', text: active ? '● ACTIVE' : '○ PAUSED' })),
      h('div', { class: 'tx-sub', text: `Target: ${t.name}` }),
      h('div', { class: 'tx-sub', text: active ? 'Typing on this computer is being sent to this device.' : 'Click here to resume typing to this device.' }),
      droid(t) && st && sameTarget(t) ? h('div', { class: 'tx-sub', text: st.ime_ready ? '● TEXT FIELD READY' : '○ WAITING FOR TEXT FIELD' }) : null,
      h('button', { class: 'btn small', type: 'button', text: 'Stop', onclick: (e) => { e.stopPropagation(); setLive(false); } }));
  }
  liveBox.addEventListener('focus', paintLive);
  liveBox.addEventListener('blur', () => { flushAll(); setTimeout(() => { if (live) paintLive(); }, 0); });
  liveBox.addEventListener('paste', (e) => {
    e.preventDefault();                                       // never inserted locally; sent to the selected device
    const t = guard(); if (!t) return;
    flushAll();
    let text = e.clipboardData ? e.clipboardData.getData('text/plain') : '';
    if (!text || !text.trim()) { show('warn', 'CLIPBOARD EMPTY'); return; }
    if (tooBig(text)) { show('bad', 'NOT SENT', TOO_LARGE); return; }
    send(t, text, 'paste');
    text = null;
  });
  liveBox.addEventListener('keydown', (e) => {
    if (e.isComposing) return;
    if ((e.ctrlKey || e.metaKey) && (e.key === 'v' || e.key === 'V')) return;   // the browser raises the paste event; Ctrl+V itself is never forwarded
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    const t = target();
    if (e.key === 'Escape') { e.preventDefault(); setLive(false); return; }
    if (!t) return;
    if (e.key === 'Backspace') { e.preventDefault(); flushTyped(); queueBackspace(t); return; }
    if (e.key === 'Enter' || NAV[e.key]) {
      e.preventDefault(); flushAll();
      pressKey(t, e.key === 'Enter' ? 'select' : NAV[e.key]);
      return;
    }
    if (e.key.length !== 1) return;                          // Tab, F-keys, Shift... are not text
    e.preventDefault();
    if (droid(t) && sameTarget(t) && st && !st.ime_ready) { show('warn', 'WAITING FOR TEXT FIELD', 'Nothing was sent. Open a text field on the TV, then type again.'); loadStatus(); return; }
    if (typedTarget && typedTarget.id !== t.id) flushTyped();
    flushBackspace();
    typedTarget = t; typedBuf += e.key;
    clearTimeout(typedTimer); typedTimer = setTimeout(flushTyped, TYPE_BUFFER_MS);
  });
  function flushTyped() {
    clearTimeout(typedTimer);
    if (!typedBuf || !typedTarget) { typedBuf = ''; return; }
    const t = typedTarget, text = typedBuf; typedBuf = ''; typedTarget = null;
    send(t, text, 'typed');
  }
  function queueBackspace(t) {
    backspaces += 1; bsTarget = t;
    clearTimeout(bsTimer); bsTimer = setTimeout(flushBackspace, TYPE_BUFFER_MS);
  }
  function flushBackspace() {
    clearTimeout(bsTimer);
    if (!backspaces || !bsTarget) { backspaces = 0; return; }
    const t = bsTarget, count = Math.min(backspaces, 50); backspaces = 0;
    const run = async () => {
      try { await api.post('/text/key', { device_id: t.id, expected_ip: t.ip, key: 'backspace', count }); }
      catch (e) { show('bad', 'NOT DELETED', e.message); }
    };
    chain = chain.then(run, run);
  }
  function flushAll() { flushTyped(); flushBackspace(); }
  function pressKey(t, key) {
    const run = async () => {
      try { await api.post(`/remote/${t.id}/${key}`); }
      catch (e) { show('bad', 'KEY NOT SENT', e.message); }
    };
    chain = chain.then(run, run);
  }

  paint();
  loadStatus();
  schedulePoll();
  return {
    el,
    refresh() { paint(); loadStatus(); },
    destroy() { destroyed = true; clearTimeout(pollTimer); clearTimeout(typedTimer); clearTimeout(bsTimer); clearTimeout(pendingTimer); pending = null; typedBuf = ''; },
  };
}
