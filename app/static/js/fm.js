import { h, tc, openModal } from './ui.js';
import { api } from './api.js';
import { state, flatLocations } from './state.js';

// Shared helpers for the 0.10.0 fleet-management screens.

// Missing information is shown as UNKNOWN. It is never guessed, never blank and never invented.
export const unk = (v) => (v === null || v === undefined || v === '' ? h('span', { class: 'faint', text: 'UNKNOWN' }) : String(v));

export const HEALTH = {
  HEALTHY: ['Healthy', 'green'], WARNING: ['Warning', 'amber'], CRITICAL: ['Critical', 'red'],
  MAINTENANCE: ['Maintenance', 'blue'], UNKNOWN: ['Unknown', 'grey'],
};
export const healthOf = (d) => (d && d.health ? d.health.state : 'UNKNOWN');

export function healthCell(d) {
  const [label, color] = HEALTH[healthOf(d)] || HEALTH.UNKNOWN;
  const why = d.health && d.health.reasons && d.health.reasons.length ? d.health.reasons.join('; ') : '';
  return h('span', { class: `status-line ${color}`, title: why }, h('span', { class: `dot ${color}` }), tc(label));
}

export const capSupported = (d, cap) => !!(d && d.capabilities && d.capabilities[cap] && d.capabilities[cap].supported);
// The one sentence the interface uses wherever a control is unavailable.
export function capNote(d, cap) {
  const c = d && d.capabilities && d.capabilities[cap];
  if (c && c.supported) return '';
  return c && c.note ? `Not supported by this provider. ${c.note[0].toUpperCase()}${c.note.slice(1)}.` : 'Not supported by this provider.';
}

export const field = (label, control, note) => h('label', { class: 'mfield' }, h('span', { class: 'kv-label', text: label }), control, note ? h('span', { class: 'mnote', text: note }) : null);
export const plural = (n, w = 'device') => `${n} ${w}${n === 1 ? '' : 's'}`;

// <select> of every location, indented by depth. `none` adds an Unassigned option with value ''.
export function locationSelect({ none = 'Unassigned', value = '', label = 'Location' } = {}) {
  const sel = h('select', { 'aria-label': label });
  if (none) sel.append(h('option', { value: '', text: none }));
  flatLocations().forEach((l) => sel.append(h('option', { value: String(l.id), text: `${' '.repeat(l.depth)}${l.name}` })));
  sel.value = value === null || value === undefined ? '' : String(value);
  return sel;
}

export const tagChips = (tags) => (tags && tags.length
  ? h('span', { class: 'tag-line', title: tags.map((t) => t.name).join(', '), text: tags.map((t) => t.name).join(' · ') })
  : h('span', { class: 'faint', text: '—' }));

export const simBadge = (d) => (d && d.simulated ? h('span', { class: 'badge sim', title: 'Simulated device - demo mode only', text: 'SIMULATED' }) : null);

export function fmtDate(iso) {
  if (!iso) return null;
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? null : d.toLocaleString(undefined, { year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
}
export const hasLocations = () => flatLocations().length > 0;
export const stateWord = (s) => (s || '').replace(/_/g, ' ').toLowerCase().replace(/^./, (c) => c.toUpperCase());

// POSSIBLE EXISTING DEVICE: ask the operator. Resolves to {resolution: 'merge'|'keep_separate', merge_into} or null (cancel).
// Nothing is ever merged without this explicit answer.
export function askDuplicate(matches) {
  return new Promise((resolve) => {
    let done = false;
    const finish = (v) => { if (!done) { done = true; resolve(v); } };
    let pick = matches[0] && matches[0].id;
    const REASON = { SAME_IP: 'Same IP address', SAME_MAC: 'Same hardware address', SAME_SERIAL: 'Same serial number', SAME_NAME: 'Same name' };
    const list = h('div', null, matches.map((x) => h('label', { class: 'kvrow', style: { cursor: 'pointer' } },
      h('span', null, matches.length > 1 ? h('input', { type: 'radio', name: 'dup', checked: x.id === pick, onchange: () => { pick = x.id; } }) : null, ` ${x.name}`),
      h('span', { class: 'dim', text: `${x.ip} · ${(x.reasons || []).map((r) => REASON[r] || r).join(', ')}` }))));
    const m = openModal({ title: 'Possible existing device',
      body: [h('p', { text: 'This device looks like one that is already in the fleet. Nothing has been added or changed yet.', style: { margin: '0 0 8px' } }), list,
        h('p', { class: 'faint', text: 'Merge keeps the existing record (name, location, groups, tags, pairing) and only updates what the device reports now. Keep separate adds a second record.', style: { fontSize: '12px' } })],
      footer: [h('button', { class: 'btn quiet', type: 'button', text: 'Cancel', onclick: () => { finish(null); m.close(); } }),
        h('button', { class: 'btn', type: 'button', text: 'Keep separate', onclick: () => { finish({ resolution: 'keep_separate' }); m.close(); } }),
        h('button', { class: 'btn primary', type: 'button', text: 'Merge', onclick: () => { finish({ resolution: 'merge', merge_into: pick }); m.close(); } })],
      onClose: () => finish(null) });
  });
}

// POST /devices with the duplicate prompt. Returns the response, or null when the operator cancelled.
export async function addDeviceChecked(body) {
  try { return await api.post('/devices', body); } catch (e) {
    if (e.code !== 'POSSIBLE_DUPLICATE') throw e;
    const a = await askDuplicate((e.data && e.data.matches) || []);
    if (!a) return null;
    return api.post('/devices', { ...body, duplicate_resolution: a.resolution, merge_into: a.merge_into });
  }
}

// Small text prompt (rename dialogs). Resolves to the trimmed text, or null when cancelled.
export function askText({ title, label, value = '', confirm = 'Save', max = 80 }) {
  return new Promise((resolve) => {
    let done = false;
    const finish = (v) => { if (!done) { done = true; resolve(v); } };
    const input = h('input', { type: 'text', maxLength: max, value, 'aria-label': label });
    const go = () => { const v = input.value.trim(); if (v) { finish(v); m.close(); } };
    input.addEventListener('keydown', (e) => { if (e.key === 'Enter') go(); });
    const m = openModal({ title, body: [h('label', { class: 'mfield' }, h('span', { class: 'kv-label', text: label }), input)],
      footer: [h('button', { class: 'btn quiet', type: 'button', text: 'Cancel', onclick: () => { finish(null); m.close(); } }), h('button', { class: 'btn primary', type: 'button', text: confirm, onclick: go })],
      onClose: () => finish(null) });
    setTimeout(() => { input.focus(); input.select(); }, 30);
  });
}

// Tag editor: tick existing tags, or type a new one. Tags are plain text labels (no colours).
export function tagEditor(selected = []) {
  const picked = new Set(selected);
  const wrap = h('div', { style: { display: 'flex', flexWrap: 'wrap', gap: '4px 14px', margin: '4px 0' } });
  const input = h('input', { type: 'text', maxLength: 40, placeholder: 'New tag', 'aria-label': 'New tag', style: { width: '130px' } });
  const err = h('span', { class: 'mnote' });
  function draw() {
    wrap.replaceChildren(...state.tags.map((t) => h('label', { class: 'check', style: { gap: '6px', fontSize: '12.5px' } },
      h('input', { type: 'checkbox', checked: picked.has(t.id), onchange: (e) => { if (e.target.checked) picked.add(t.id); else picked.delete(t.id); } }), t.name)));
    if (!state.tags.length) wrap.append(h('span', { class: 'faint', text: 'No tags yet.' }));
  }
  async function add() {
    const v = input.value.trim(); if (!v) return; err.textContent = '';
    try { const r = await api.post('/tags', { name: v }); state.tags = r.tags; picked.add(r.tag.id); input.value = ''; draw(); } catch (e) {
      const ex = state.tags.find((t) => t.name.toLowerCase() === v.toLowerCase());
      if (ex) { picked.add(ex.id); input.value = ''; draw(); } else err.textContent = e.message;
    }
  }
  input.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); add(); } });
  draw();
  return { el: h('div', null, wrap, h('div', { style: { display: 'flex', gap: '6px', alignItems: 'center' } }, input, h('button', { class: 'btn tiny', type: 'button', text: 'Add tag', onclick: add }), err)), getIds: () => [...picked] };
}
