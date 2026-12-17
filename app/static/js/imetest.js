import { api } from './api.js';
import { h, clear, toast, busy } from './ui.js';

// GOOGLE TV IME TRACE (engineering view). Shows exactly what the Remote v2 keyboard channel did, with an event timeline.
//   1. START IME TRACE   2. open native Google TV Search on the TV   3. watch the live events (show request, field status, batch edit, counters)
//   4. SEND GOOGLE TV TEST (always exactly "GOOGLE TV TEST"; refused with IME SESSION NOT READY if the TV has supplied no IME state)   5. look at the television.
// Nothing here shows or logs field text; the timeline holds message types, counters and lengths only.
const POLL_MS = 1500;
const yn = (v) => (v === true ? 'YES' : v === false ? 'NO' : v === null || v === undefined ? 'unknown' : String(v));

export function createImeTest({ getDevice }) {
  const summary = h('div');
  const timeline = h('div', { class: 'console', role: 'log', 'aria-live': 'off', style: { maxHeight: '220px' } });
  const result = h('div');
  const causes = h('div');
  const confirm = h('div', { class: 'toolbar hidden' });
  const banner = h('div', { class: 'notice warn hidden' });
  const readyBox = h('div');
  let timer = null;
  let lastFor = null;

  const el = h('div', { class: 'panel' }, h('h3', { class: 'section-title', text: 'Google TV IME Trace' }),
    h('div', { class: 'page-note', text: 'Uses Android TV Remote v2 only. Click START IME TRACE, then open a native Google TV Search text field on the television and watch the events arrive. SEND GOOGLE TV TEST sends exactly “GOOGLE TV TEST” through the library’s own send_text on this same session, and only once the TV has supplied its IME state. “Command sent” never means the text appeared: only the television shows that.' }),
    h('div', { class: 'toolbar' },
      h('button', { class: 'btn small primary', type: 'button', text: 'START IME TRACE', onclick: (e) => act(e.currentTarget, 'listen') }),
      h('button', { class: 'btn small', type: 'button', text: 'SEND GOOGLE TV TEST', onclick: (e) => act(e.currentTarget, 'send-test') }),
      h('button', { class: 'btn small', type: 'button', title: 'Engineering experiment: copies the show request’s field counter into the library before sending', text: 'Send using show-request counter (experiment)', onclick: (e) => act(e.currentTarget, 'send-test', { experiment_seed_field_counter: true }) }),
      h('button', { class: 'btn small', type: 'button', text: 'Refresh', onclick: () => load() })),
    h('div', { class: 'toolbar' }, h('span', { class: 'kv-label', text: 'On the television, did you see' }),
      h('button', { class: 'btn small', type: 'button', text: '“Use keyboard on mobile device screen”', onclick: () => observe('virtual_keyboard_message', true) }),
      h('button', { class: 'btn small', type: 'button', text: 'The normal TV keyboard stays', onclick: () => observe('onscreen_keyboard_remains', true) })),
    banner, readyBox, summary, h('h4', { class: 'section-title', text: 'Event timeline' }), timeline, result, confirm, causes);

  const row = (k, v) => h('tr', null, h('td', { text: k }), h('td', { class: 'mono', text: String(v) }));

  function paint(r) {
    clear(summary); clear(timeline); clear(causes); clear(result); clear(readyBox);
    banner.classList.toggle('hidden', r.ok !== false || !r.message);
    banner.textContent = r.ok === false ? `${r.message || 'Failed'}${r.exception ? ' (' + r.exception + ')' : ''}` : '';
    if (r.ok === false && !r.state) return;
    const c = r.library_counters || {};
    readyBox.append(h('div', { class: `notice ${r.ime_ready ? 'ok' : 'warn'}` },
      h('div', null, h('strong', { text: 'IME READY: ' + (r.ime_ready ? 'YES' : 'NO') }), h('span', { class: 'faint', text: r.ime_ready ? '' : '  —  IME SESSION NOT READY' })),
      h('div', { class: 'mono', text: `IME COUNTER: ${r.ime_counter ?? 'unavailable'}    FIELD COUNTER: ${r.field_counter ?? 'unavailable'}    TEXT FIELD SIGNAL: ${r.text_field_signal || 'NOT RECEIVED'}` }),
      r.ime_ready ? null : h('div', { class: 'faint', text: r.ime_ready_text || '' })));
    summary.append(h('table', { class: 'tbl' }, h('tbody', null,
      h('tr', null, h('td', { text: 'REMOTE V2' }), h('td', { class: 'mono', text: '' })),
      row('Connected', yn(r.remote_connected)), row('State', r.state),
      row('REMOTE CONFIGURE received', yn(r.configure_received)), row('REMOTE START received', yn(r.start_received)),
      row('Features requested by the controller', r.features_requested || 'unknown'), row('Features the TV supports', r.features_tv || 'unknown'),
      row('ACTIVE features sent', r.features_active || 'unknown'),
      row('IME enabled by controller', yn(r.ime_requested)), row('IME negotiated with the TV', yn(r.ime_negotiated)),
      row('IME show request received', yn(r.show_request_received)), row('Text field status received', yn(r.text_field_status_received)),
      row('IME key inject received', yn(r.key_inject_received)), row('IME batch edit received', yn(r.batch_edit_received)),
      row('Field counter (from the TV)', r.field_counter === null || r.field_counter === undefined ? 'unknown' : r.field_counter),
      row('IME counter (from the TV)', r.ime_counter === null || r.ime_counter === undefined ? 'unknown' : r.ime_counter),
      row('Counters send_text would use now', `ime=${c.ime_counter ?? '?'}  field=${c.field_counter ?? '?'}`),
      row('TV announced a different field counter than the library holds', yn(r.tv_field_counter_differs)), row('Focus state', r.focus), row('send_text available', yn(r.send_text_available)),
      row('Messages from the TV (IME / other / errors)', `${(r.ime_message_counts ? r.ime_message_counts.show_request + r.ime_message_counts.key_inject + r.ime_message_counts.batch_edit : 0)} / ${r.other_messages ?? 0} / ${r.device_errors ?? 0}`),
      row('Library', `androidtvremote2 ${r.library_version || '?'}  ·  TV software ${r.device_version || 'unknown'}`))));
    const ev = r.timeline || [];
    if (!ev.length) timeline.append(h('div', { class: 'faint', text: 'No events yet. Press START IME TRACE.' }));
    for (const e of ev) {
      timeline.append(h('div', { class: 'console-line' }, h('span', { class: 'mono faint', text: e.time + ' ' }),
        h('strong', { text: e.kind }), h('span', { class: 'faint', text: e.detail ? '  ' + e.detail : '' })));
    }
    timeline.scrollTop = timeline.scrollHeight;
    const lt = r.last_text_send;
    if (lt) {
      result.append(h('table', { class: 'tbl' }, h('tbody', null,
        h('tr', null, h('td', { text: 'LAST TEXT SEND' }), h('td', { class: 'mono', text: lt.result })),
        row('Send state', lt.state || ''), row('Level reached', lt.level), row('Text length', lt.chars),
        row('IME counter used / field counter used', `${lt.ime_counter ?? '?'} / ${lt.field_counter ?? '?'}`),
        row('Counters afterwards (library)', lt.counters_after ? `ime=${lt.counters_after.ime_counter} field=${lt.counters_after.field_counter}` : '—'),
        row('Protocol errors / closure after send', (lt.protocol_errors || []).join(', ') || 'none'),
        row('TV IME traffic afterwards', lt.tv_responded ? `YES (${(lt.responses_after_send || []).join(', ')})` : 'none seen'),
        row('Exception', lt.exception || 'none'), row('Operator observation', lt.visual || 'not recorded'))));
      confirm.classList.toggle('hidden', lt.result !== 'SUCCESS');
    } else confirm.classList.add('hidden');
    if (r.causes) {
      causes.append(h('h4', { class: 'section-title', text: 'If the text did not appear: which cause?' }),
        h('table', { class: 'tbl' }, h('tbody', null, r.causes.map((x) => h('tr', null, h('td', { class: 'mono', text: x.code }),
          h('td', { text: ({ A: 'No IME show request received', B: 'Text field status not received', C: 'IME not enabled / not negotiated', D: 'Field counter unavailable', E: 'IME counter not taken from the TV', F: 'Batch edit rejected by the TV', G: 'Connection not authenticated', H: 'Library raised an exception', I: 'Library reported success but the TV ignored it', J: 'Remote Service / version incompatibility' })[x.code] }),
          h('td', { class: 'mono', text: x.state }), h('td', { class: 'faint', text: x.evidence }))))));
    }
  }

  async function load() {
    const d = getDevice();
    if (!d) { clear(summary); return; }
    try {
      const r = await api.get(`/diagnostics/${d.id}/ime`);
      if (getDevice() && getDevice().id === d.id) { lastFor = d.id; paint(r); }
    } catch (e) { /* a poll must stay quiet */ }
  }
  async function observe(item, value) {
    const d = getDevice();
    if (!d) return;
    try { paint(await api.post(`/diagnostics/${d.id}/ime/observe`, { item, value })); toast('Recorded', 'ok', 2000); }
    catch (e) { toast(e.message, 'error', 5000); }
  }
  async function act(btn, what, payload) {
    const d = getDevice();
    if (!d) return;
    await busy(btn, async () => {
      try { paint(await api.post(`/diagnostics/${d.id}/ime/${what}`, payload)); }
      catch (e) { if (e.data && e.data.state) paint(e.data); else toast(e.message, 'error', 5000); }
    });
  }
  async function observed(seen) {
    const d = getDevice();
    if (!d) return;
    try { paint(await api.post(`/diagnostics/${d.id}/ime/confirm`, { seen })); toast('Recorded', 'ok', 2000); }
    catch (e) { toast(e.message, 'error', 5000); }
  }
  confirm.append(h('span', { class: 'kv-label', text: 'What does the television show?' }),
    h('button', { class: 'btn small', type: 'button', text: 'GOOGLE TV TEST is visible', onclick: () => observed(true) }),
    h('button', { class: 'btn small', type: 'button', text: 'Nothing appeared', onclick: () => observed(false) }));

  function tick() {
    clearTimeout(timer);
    timer = setTimeout(async () => {
      if (!el.isConnected) { timer = null; return; }
      if (!document.hidden) await load();
      tick();
    }, POLL_MS);
  }
  return {
    el, start() { load(); tick(); },
    reset() { lastFor = null; clear(summary); clear(timeline); clear(result); clear(causes); confirm.classList.add('hidden'); banner.classList.add('hidden'); },
  };
}
