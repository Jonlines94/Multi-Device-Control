import { api } from './api.js';
import { h, clear, toast, busy } from './ui.js';

// KEYBOARD DIAGNOSTICS: text_get / text_clear / text_append / text_set each tested on their own.
// The focus pill comes from a real read (text_get), because pyatv's focus flag is event-driven and can be stale.
// Only the fixed test string is ever sent; the field's content is never shown - only its length.
const PILL = { FOCUSED: ['green', 'Text field focused'], 'Not focused': ['amber', 'No focused text field'], UNKNOWN: ['grey', 'Focus unknown'] };

export function createKeyboardTest({ getDevice }) {
  const pill = h('span', { class: 'badge grey', text: 'Not checked' });
  const out = h('div', { class: 'kb-out' });
  const el = h('div', { class: 'panel' }, h('h3', { class: 'section-title', text: 'Keyboard diagnostics' }));

  function show(r) {
    const [c, t] = PILL[r.focus] || PILL.UNKNOWN;
    pill.className = `badge ${c}`; pill.textContent = t;
    clear(out);
    out.append(h('div', { class: `notice ${r.ok ? 'ok' : r.code === 'NO_FIELD' ? 'warn' : 'error'}`, text: `${r.test.toUpperCase()}: ${r.message}` }),
      h('table', { class: 'tbl' }, h('tbody', null, (r.steps || []).map((s) => h('tr', null,
        h('td', { class: 'mono', text: s.name }), h('td', { text: s.ok ? 'SUCCESS' : `FAILED (${s.code})` }),
        h('td', { class: 'faint', text: s.length !== undefined && s.length !== null ? `${s.length} characters` : (s.ok ? '' : s.message) }),
        h('td', { class: 'mono faint', text: `${s.ms} ms${s.protocol ? ' · ' + s.protocol : ''}` }))))));
  }

  async function run(btn, test) {
    const d = getDevice();
    if (!d) return;
    await busy(btn, async () => {
      try { show(await api.post(`/diagnostics/${d.id}/keyboard/${test}`)); }
      catch (e) { toast(e.message, 'error', 5000); }
    });
  }
  const b = (label, test, cls = '') => h('button', { class: `btn small ${cls}`, type: 'button', text: label, onclick: (e) => run(e.currentTarget, test) });

  // Capability (what the platform can do) is separate from readiness (what is possible right now).
  const readyOut = h('div', { class: 'kb-ready faint' });
  async function checkReady(btn) {
    const d = getDevice();
    if (!d) return;
    await busy(btn, async () => {
      try {
        const r = await api.get(`/text/${d.id}/status`);
        clear(readyOut);
        readyOut.append(h('table', { class: 'tbl' }, h('tbody', null,
          h('tr', null, h('td', { text: 'Text input' }), h('td', { text: r.capability })),
          h('tr', null, h('td', { text: 'Current readiness' }), h('td', { text: r.readiness === 'READY' ? 'READY' : `BLOCKED — ${(r.reason || '').toUpperCase()}` })),
          h('tr', null, h('td', { text: 'Focus reporting' }), h('td', { text: r.focus_reporting ? `AVAILABLE (${r.focus})` : `Not reported yet (${r.focus})` })))));
      } catch (e) { toast(e.message, 'error', 5000); }
    });
  }
  const yn = (v) => (v === true ? 'YES' : v === false ? 'NO' : String(v));
  async function checkIme(btn) {
    const d = getDevice();
    if (!d) return;
    await busy(btn, async () => {
      try {
        const r = await api.get(`/diagnostics/${d.id}/ime`);
        clear(readyOut);
        if (!r.ok) { readyOut.append(h('div', { class: 'notice warn', text: r.message })); return; }
        const row = (k, v) => h('tr', null, h('td', { text: k }), h('td', { text: String(v) }));
        const last = r.last_text_send ? `${r.last_text_send.result} (${r.last_text_send.at})` : 'none yet';
        readyOut.append(h('table', { class: 'tbl' }, h('tbody', null,
          row('Text input', `${r.text_input} — ${r.detail}`), row('State', r.state),
          row('Remote v2 connected', yn(r.remote_connected)), row('IME requested', yn(r.ime_requested)),
          row('IME negotiated', yn(r.ime_negotiated)), row('IME messages received', yn(r.ime_messages_received)),
          row('Text field status received', yn(r.text_field_status_received)),
          row('Field counter', r.field_counter === null ? '—' : r.field_counter),
          row('Focus state', r.focus), row('send_text available', yn(r.send_text_available)),
          row('Last text send', last))));
      } catch (e) { toast(e.message, 'error', 5000); }
    });
  }
  async function appleTrace(btn) {
    const d = getDevice();
    if (!d) return;
    await busy(btn, async () => {
      try {
        const r = await api.get(`/diagnostics/${d.id}/keyboard-trace`);
        clear(readyOut);
        if (!r.ok) { readyOut.append(h('div', { class: 'notice warn', text: r.message })); return; }
        const row = (k, v) => h('tr', null, h('td', { text: k }), h('td', { class: 'mono', text: String(v) }));
        readyOut.append(h('table', { class: 'tbl' }, h('tbody', null,
          row('Companion connected', r.companion_connected ? 'YES' : 'NO'), row('TextFocusState', `${r.text_focus_state} (${r.focus})`),
          row('TextGet availability', r.features.TextGet), row('TextSet availability', r.features.TextSet),
          row('TextAppend availability', r.features.TextAppend), row('TextClear availability', r.features.TextClear),
          row('Serviced by', r.serviced_by))), h('div', { class: 'faint', text: r.note }));
      } catch (e) { toast(e.message, 'error', 5000); }
    });
  }
  el.append(
    h('div', { class: 'toolbar' }, h('button', { class: 'btn small', type: 'button', text: 'Apple TV keyboard trace', onclick: (e) => appleTrace(e.currentTarget) }),
      h('button', { class: 'btn small', type: 'button', text: 'Check text input readiness', onclick: (e) => checkReady(e.currentTarget) }),
      h('button', { class: 'btn small', type: 'button', text: 'Google TV keyboard channel', onclick: (e) => checkIme(e.currentTarget) })),
    readyOut,
    h('div', { class: 'page-note', text: 'On the Apple TV open a text field (for example a search box), then test. Writes send only the fixed text “DESTINY TEST” and are checked by reading the field back; its contents are never shown or logged.' }),
    h('div', { class: 'toolbar' }, h('span', { class: 'kv-label', text: 'Focus' }), pill, b('Refresh focus', 'focus', 'primary')),
    h('div', { class: 'toolbar' }, b('TEST text_get', 'get'), b('TEST text_append', 'append'), b('TEST text_set (replaces field)', 'set'), b('TEST text_clear (empties field)', 'clear')),
    out);
  return { el, reset() { pill.className = 'badge grey'; pill.textContent = 'Not checked'; clear(out); clear(readyOut); } };
}
