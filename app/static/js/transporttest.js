import { api } from './api.js';
import { h, clear, busy } from './ui.js';

// GOOGLE TV TEXT TRANSPORT TEST (engineering). One method at a time, only with the engineering test texts.
// "SENT" is a protocol status. What the television showed is recorded separately: VISIBLE PASS / VISIBLE FAIL.
export function createTransportTest({ getDevice }) {
  const body = h('div');
  const note = h('div', { class: 'notice warn hidden' });
  const textSel = h('select', { 'aria-label': 'Engineering test text' });
  const el = h('div', { class: 'panel' }, h('h3', { class: 'section-title', text: 'Google TV Text Lab' }),
    h('div', { class: 'page-note', text: 'Engineering only. Open a native Google TV Search field on the television, pick a test text, run ONE method, look at the television and record what you saw. A method that says SENT has only been handed to the transport.' }),
    h('div', { class: 'toolbar' }, h('span', { class: 'kv-label', text: 'Test text' }), textSel,
      h('button', { class: 'btn small', type: 'button', text: 'Refresh', onclick: () => load() })), note, body);
  const base = () => `/diagnostics/${getDevice().id}/ime/transport`;
  let texts = [];

  function paint(m) {
    clear(body);
    if (m.allowed_texts && !texts.length) { texts = m.allowed_texts; texts.forEach((t) => textSel.append(h('option', { value: t, text: t }))); }
    note.classList.toggle('hidden', !m.warning); note.textContent = m.warning || '';
    const kv = (k, v) => h('tr', null, h('td', { text: k }), h('td', { class: 'mono', text: v === null || v === undefined ? 'unknown' : String(v) }));
    body.append(h('table', { class: 'tbl' }, h('tbody', null,
      kv('REMOTE V2 CONNECTED', m.remote_connected ? 'YES' : 'NO'), kv('IME NEGOTIATED', m.ime_negotiated),
      kv('CURRENT IME TARGET', m.ime_target ? `${m.ime_target}${m.ime_target_label ? ' (' + m.ime_target_label + ')' : ''}` : 'none reported'),
      kv('Session generation / basis', m.session ? `${m.session.generation} / ${m.session.basis || 'none'}${m.session.invalidated_by ? ' (last ended by: ' + m.session.invalidated_by + ')' : ''}` : 'no session'),
      kv('Caret (TV selection + our edits)', m.session ? m.session.caret : null),
      kv('Counters were received for', m.counters_belong_to), kv('FIELD COUNTER (library)', m.field_counter), kv('IME COUNTER (library)', m.ime_counter),
      kv('Field counter of the key-inject target', m.key_field_counter), kv('TV show-request field counter', m.tv_field_counter))));
    const tb = h('tbody');
    (m.methods || []).forEach((r) => tb.append(h('tr', null,
      h('td', { class: 'mono', text: r.method }), h('td', { text: r.label }),
      h('td', { class: 'mono', text: r.protocol + (r.detail && r.protocol !== 'SENT' ? ' — ' + r.detail : '') }),
      h('td', { class: 'mono', text: r.visible }),
      h('td', null,
        r.method === 'REF' ? null : h('button', { class: 'btn small', type: 'button', text: 'Run', onclick: (e) => run(e.currentTarget, r.method) }),
        r.method === 'REF' ? h('button', { class: 'btn small', type: 'button', text: 'TEXT APPEARED', onclick: (e) => post(e.currentTarget, 'external', { seen: true }) }) : null,
        r.method === 'REF' ? h('button', { class: 'btn small', type: 'button', text: 'NO TEXT', onclick: (e) => post(e.currentTarget, 'external', { seen: false }) }) : null,
        r.run && r.protocol === 'SENT' ? h('button', { class: 'btn small', type: 'button', text: 'TEXT APPEARED', onclick: (e) => mark(e.currentTarget, r.run, true) }) : null,
        r.run && r.protocol === 'SENT' ? h('button', { class: 'btn small', type: 'button', text: 'NO TEXT', onclick: (e) => mark(e.currentTarget, r.run, false) }) : null))));
    const refRun = (m.methods || []).find((r) => r.method === 'REF');
    body.append(h('div', { class: 'toolbar' }, h('span', { class: 'kv-label', text: 'Feature profile' }),
      ...['default', 'reference'].map((p) => h('button', { class: `btn small${m.feature_profile === p ? ' primary' : ''}`, type: 'button', text: p, onclick: (e) => post(e.currentTarget, 'profile', { profile: p }) })),
      h('span', { class: 'kv-label', text: 'Product text transport' }),
      ...['session', 'native', 'reference'].map((p) => h('button', { class: `btn small${m.default_method === p ? ' primary' : ''}`, type: 'button', text: p, title: 'Refused unless this method has a recorded VISIBLE PASS', onclick: (e) => post(e.currentTarget, 'default', { method: p }) }))));
    body.append(h('div', { class: 'faint', text: `Features offered/active: ${m.features_active || 'unknown'}  ·  TV supports: ${m.features_tv || 'unknown'}` }));
    body.append(h('table', { class: 'tbl' }, h('thead', null, h('tr', null, ['METHOD', 'DESCRIPTION', 'RESULT (protocol)', 'VISIBLE', ''].map((t) => h('th', { text: t })))), tb));
  }
  async function load() {
    try { paint(await api.get(base())); } catch (e) { note.classList.remove('hidden'); note.textContent = e.message || 'Failed'; }
  }
  async function run(btn, method) {
    await busy(btn, async () => {
      try { paint(await api.post(`${base()}/run`, { method, text: textSel.value })); } catch (e) { if (e.data) paint(e.data); note.classList.remove('hidden'); note.textContent = e.message || 'Failed'; }
    });
  }
  async function post(btn, what, payload) {
    await busy(btn, async () => { try { paint(await api.post(`${base()}/${what}`, payload)); note.classList.add('hidden'); } catch (e) { if (e.data && e.data.methods) paint(e.data); note.classList.remove('hidden'); note.textContent = e.message || 'Failed'; } });
  }
  async function mark(btn, runId, seen) {
    await busy(btn, async () => { try { paint(await api.post(`${base()}/visible`, { run: runId, seen })); } catch (e) { note.classList.remove('hidden'); note.textContent = e.message || 'Failed'; } });
  }
  return { el, load, reset() { clear(body); texts = []; clear(textSel); note.classList.add('hidden'); } };
}
