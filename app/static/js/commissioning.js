import { api } from './api.js';
import { h, clear, toast, openModal, busy, confirmDialog, spinner } from './ui.js';
import { icon } from './icons.js';
import { state, on, loadDevices, loadLocations, loadTags } from './state.js';
import { shell, cmdButton } from './shell.js';
import { field, plural, stateWord, fmtDate, askText } from './fm.js';
import { openPairModal } from './pairing.js';
import { openDeviceModal } from './devicemodal.js';
import { appTarget } from './operations.js';

// COMMISSIONING: take new devices from "found" to "commissioned", one checked step at a time.
// Sessions are saved after every step, so closing the browser or restarting the server loses nothing.
// A device is never commissioned automatically: [Complete commissioning] is always the operator's decision.
const WORD = { NOT_RUN: 'Not run', PASS: 'Pass', WARNING: 'Warning', FAIL: 'Fail', NOT_SUPPORTED: 'Not supported', REQUIRES_ACTION: 'Requires action' };
const OVERALL = { READY: 'Ready', READY_WITH_WARNINGS: 'Ready with warnings', NOT_READY: 'Not ready' };
let meta = null;
let current = null;          // session being worked on
let testApp = '';            // index into state.favourites, or ''

async function loadMeta() { if (!meta) meta = (await api.get('/commissioning/meta')).stages; return meta; }

export async function startCommissioning(ids, name) {
  try {
    const r = await api.post('/commissioning/sessions', { name: name || '', device_ids: ids });
    location.hash = `#/commissioning/${r.session.id}`;
  } catch (e) { toast(e.message, 'error', 5000); }
}

function newSessionDialog(preselect = []) {
  const picked = new Set(preselect);
  const name = h('input', { type: 'text', maxLength: 80, placeholder: 'Optional, e.g. Deck 3 refit', 'aria-label': 'Session name' });
  const q = h('input', { type: 'text', placeholder: 'Filter devices', 'aria-label': 'Filter devices' });
  const list = h('div', { class: 'tbl-wrap', style: { maxHeight: '300px', marginTop: '8px' } });
  const count = h('span', { class: 'faint' });
  const rows = [...state.devices].sort((a, b) => (a.commission_status === 'COMMISSIONED') - (b.commission_status === 'COMMISSIONED') || a.room_name.localeCompare(b.room_name, undefined, { numeric: true }));
  function draw() {
    clear(list);
    const t = q.value.trim().toLowerCase();
    rows.filter((d) => !t || d.room_name.toLowerCase().includes(t) || (d.ip || '').includes(t)).forEach((d) => list.append(
      h('label', { class: 'kvrow', style: { cursor: 'pointer', padding: '0 6px' } },
        h('span', null, h('input', { type: 'checkbox', checked: picked.has(d.id), onchange: (e) => { if (e.target.checked) picked.add(d.id); else picked.delete(d.id); count.textContent = `${picked.size} selected`; } }), ` ${d.room_name}`),
        h('span', { class: 'faint', text: `${d.commission_status === 'COMMISSIONED' ? 'Commissioned' : 'Not commissioned'} · ${d.ip}` }))));
    count.textContent = `${picked.size} selected`;
  }
  q.addEventListener('input', draw);
  const m = openModal({ title: 'New commissioning session', body: [field('Name', name), h('div', { class: 'kv-label', text: 'Devices to commission', style: { marginTop: '12px' } }), q, list, count],
    footer: [h('button', { class: 'btn quiet', type: 'button', text: 'Cancel', onclick: () => m.close() }),
      h('button', { class: 'btn primary', type: 'button', text: 'Start session', onclick: () => { if (!picked.size) { toast('Choose at least one device', 'warn'); return; } m.close(); startCommissioning([...picked], name.value.trim()); } })] });
  draw();
}

function stageChip(def, st) {
  const state_ = (st && st.state) || 'NOT_RUN';
  const tip = `${def.label}: ${WORD[state_]}${st && st.message ? ` - ${st.message}` : ''}${def.required ? ' (required)' : ''}`;
  return h('span', { class: `stg ${state_}`, title: tip, 'aria-label': tip }, h('span', { class: 'dot' }), def.label + (def.required ? ' *' : ''));
}

export const commissioningPage = {
  id: 'commissioning', label: 'Commissioning',
  async render(root) {
    await loadMeta().catch(() => {});
    const sid = Number((location.hash.replace(/^#\//, '').split('/')[1]) || 0) || null;
    shell.setPage({ title: 'Commissioning', actions: [cmdButton({ label: 'New session', icon: 'plus', primary: true, onclick: () => newSessionDialog() })] });
    this.root = root; this.sid = sid;
    this.body = h('div'); root.append(this.body);
    this.offs = [on('devices', () => { if (this.sid && current) this.drawSession(); })];
    if (sid) await this.openSession(sid); else await this.drawList();
  },
  async drawList() {
    current = null; clear(this.body);
    let sessions = [];
    try { sessions = (await api.get('/commissioning/sessions')).sessions; } catch (e) { this.body.append(h('div', { class: 'faint', text: e.message })); return; }
    shell.setMeta(plural(sessions.length, 'session'));
    this.body.append(h('p', { class: 'dim', text: 'Work through new devices step by step: identify, name, place, pair, test, and finally commission. Each session is saved as you go.', style: { margin: '0 0 12px', maxWidth: '70ch' } }));
    if (!sessions.length) { this.body.append(h('div', { class: 'empty' }, h('h3', { text: 'No commissioning sessions' }), h('p', { text: 'Start a session with the devices you are bringing into service.' }), h('button', { class: 'btn primary', type: 'button', text: 'New session', onclick: () => newSessionDialog() }))); return; }
    this.body.append(h('table', { class: 'grid' }, h('thead', null, h('tr', null, ['Session', 'Devices', 'Updated', ''].map((t) => h('th', { text: t })))),
      h('tbody', null, sessions.map((s) => h('tr', { tabindex: 0, onclick: () => { location.hash = `#/commissioning/${s.id}`; }, onkeydown: (e) => { if (e.key === 'Enter') location.hash = `#/commissioning/${s.id}`; } },
        h('td', null, h('span', { class: 'cname', text: s.name })), h('td', { text: String(s.device_count) }), h('td', { class: 'dim', text: fmtDate(s.updated_at) || 'UNKNOWN' }),
        h('td', { style: { textAlign: 'right' } }, h('button', { class: 'btn tiny quiet', type: 'button', text: 'Delete', onclick: async (e) => {
          e.stopPropagation();
          if (await confirmDialog({ title: 'Delete session', message: `Delete “${s.name}”? Devices and their commissioning status are not affected.`, confirmLabel: 'Delete', danger: true })) { await api.del(`/commissioning/sessions/${s.id}`); this.drawList(); }
        } })))))));
  },
  async openSession(sid) {
    try { current = (await api.get(`/commissioning/sessions/${sid}`)).session; } catch (e) { toast(e.message, 'error'); location.hash = '#/commissioning'; return; }
    this.sid = sid; this.drawSession();
  },
  drawSession() {
    const s = current; clear(this.body);
    shell.setMeta(`${s.name} · ${plural(s.devices.length)}`);
    const apps = state.favourites;
    const appSel = h('select', { 'aria-label': 'Test application', onchange: (e) => { testApp = e.target.value; } }, h('option', { value: '', text: 'Default test application' }), apps.map((f, i) => h('option', { value: String(i), text: f.name })));
    appSel.value = testApp;
    const runAll = h('button', { class: 'btn primary', type: 'button', onclick: (e) => busy(e.currentTarget, async () => {
      try { const r = await api.post(`/commissioning/sessions/${s.id}/run`, {}); current = r.session; toast('Checks finished', 'ok'); } catch (err) { toast(err.message, 'error', 5000); }
      this.drawSession();
    }) }, icon('play', 13), 'Run checks on all');
    this.body.append(h('div', { class: 'toolbar' },
      h('a', { class: 'btn small quiet', href: '#/commissioning', text: 'All sessions', style: { textDecoration: 'none' } }), h('span', { class: 'spacer' }),
      h('label', { class: 'dim', style: { fontSize: '12px', display: 'flex', gap: '6px', alignItems: 'center' } }, 'App launch test uses', appSel), runAll),
    h('p', { class: 'snote', text: 'Stages marked * are required. Tests that send a command show Pass when the device accepts it; use Confirm visually when you have seen it happen on the screen. Not supported is never a failure.' }));
    s.devices.forEach((d) => this.body.append(this.deviceBlock(s, d)));
  },
  deviceBlock(s, d) {
    const dev = d.device;
    const name = dev ? dev.name : 'Device removed';
    const live = state.devices.find((x) => x.id === d.device_id);
    const done = !!d.completed_at;
    const act = async (fn, okMsg) => { try { const r = await fn(); if (r && r.session) current = r.session; else current = (await api.get(`/commissioning/sessions/${s.id}`)).session; if (okMsg) toast(okMsg, 'ok'); } catch (e) { toast(e.message, 'error', 5000); } await loadDevices().catch(() => {}); this.drawSession(); };
    const run = (stages) => (e) => busy(e.currentTarget, () => {
      const body = { stages };
      if (testApp !== '' && live) { const t = appTarget(state.favourites[Number(testApp)], live); if (t) body.app = t; }
      return act(() => api.post(`/commissioning/sessions/${s.id}/devices/${d.device_id}/run`, body));
    });
    const stageDefs = meta || [];
    const notes = h('input', { type: 'text', maxLength: 1000, value: d.notes || '', placeholder: 'Notes for the report', 'aria-label': `Notes for ${name}`, style: { flex: 1, minWidth: '160px' },
      onchange: (e) => api.put(`/commissioning/sessions/${s.id}/devices/${d.device_id}/notes`, { notes: e.target.value }).catch((err) => toast(err.message, 'error')) });
    const overallLabel = done ? 'Commissioned' : OVERALL[d.overall] || stateWord(d.overall);
    const overridable = stageDefs.filter((x) => x.overridable && d.stages[x.id] && ['PASS', 'WARNING', 'FAIL', 'REQUIRES_ACTION'].includes(d.stages[x.id].state));
    const confirmVisual = async (def) => {
      const note = await askText({ title: `Confirm ${def.label.toLowerCase()} visually`, label: 'What did you see? (recorded in the report)', confirm: 'Confirm', max: 200 });
      if (note) act(() => api.post(`/commissioning/sessions/${s.id}/devices/${d.device_id}/confirm`, { stage: def.id, note }), 'Recorded as confirmed by the operator');
    };
    const blockers = (d.blockers || []).map((b) => (stageDefs.find((x) => x.id === b.stage) || {}).label || b.stage);
    return h('div', { class: 'cdev' },
      h('div', { style: { display: 'flex', gap: '12px', alignItems: 'baseline', flexWrap: 'wrap' } },
        h('h3', { text: name }), dev ? h('span', { class: 'cmeta', text: `${dev.platform || ''}${dev.ip ? ` · ${dev.ip}` : ''}${dev.location ? ` · ${dev.location}` : ''}` }) : null,
        h('span', { class: `overall ${done ? 'READY' : d.overall}`, text: overallLabel })),
      h('div', { class: 'stages' }, stageDefs.map((def) => stageChip(def, d.stages[def.id]))),
      !done && blockers.length ? h('div', { class: 'snote', text: `Still needed: ${blockers.join(', ')}.` }) : null,
      (d.warnings || []).length ? h('div', { class: 'snote', text: (d.warnings || []).map((w) => `${(stageDefs.find((x) => x.id === w.stage) || {}).label || w.stage}: ${WORD[w.state]}${w.message ? ` - ${w.message}` : ''}`).join(' · ') }) : null,
      done ? h('div', { class: 'snote', text: `Commissioned ${fmtDate(d.completed_at) || ''}` }) : null,
      h('div', { class: 'cactions' },
        live ? h('button', { class: 'btn small', type: 'button', text: d.stages.PAIR && d.stages.PAIR.state === 'PASS' ? 'Re-pair' : 'Pair', onclick: () => openPairModal({ name: live.room_name, ip: live.ip, provider: live.provider, onPaired: async () => { await loadDevices(); act(() => api.post(`/commissioning/sessions/${s.id}/devices/${d.device_id}/run`, { stages: ['PAIR', 'IDENTIFY'] })); } }) }) : null,
        live ? h('button', { class: 'btn small', type: 'button', onclick: () => { openDeviceModal(d.device_id); } }, icon('edit', 12), 'Name, location, groups') : null,
        h('button', { class: 'btn small', type: 'button', text: 'Run checks', onclick: run(null) }),
        stageDefs.filter((x) => x.active_test).map((def) => h('button', { class: 'btn small quiet', type: 'button', text: def.label, title: `Run only: ${def.label}`, onclick: run([def.id]) })),
        overridable.map((def) => h('button', { class: 'btn small quiet', type: 'button', text: `Confirm ${def.label.toLowerCase()} visually`, onclick: () => confirmVisual(def) }))),
      h('div', { class: 'cactions' }, notes,
        h('a', { class: 'btn small', href: `/api/commissioning/sessions/${s.id}/devices/${d.device_id}/report`, target: '_blank', rel: 'noopener', text: 'Open report', style: { textDecoration: 'none' } }),
        h('a', { class: 'btn small quiet', href: `/api/commissioning/sessions/${s.id}/devices/${d.device_id}/report?download=true`, text: 'Download report', style: { textDecoration: 'none' } }),
        done ? null : h('button', { class: 'btn primary small', type: 'button', text: 'COMPLETE COMMISSIONING', disabled: d.overall === 'NOT_READY',
          title: d.overall === 'NOT_READY' ? 'Required stages have not passed yet' : 'Marks this device as commissioned. Nothing is commissioned automatically.',
          onclick: async () => {
            if (!(await confirmDialog({ title: 'Complete commissioning', message: `Mark ${name} as commissioned?${d.overall === 'READY_WITH_WARNINGS' ? ' Some stages finished with warnings; they will be listed in the report.' : ''}`, confirmLabel: 'Complete commissioning' }))) return;
            act(() => api.post(`/commissioning/sessions/${s.id}/devices/${d.device_id}/complete`), `${name} commissioned`);
          } })));
  },
  cleanup() { (this.offs || []).forEach((f) => f()); current = null; this.sid = null; },
};
