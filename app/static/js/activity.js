import { api } from './api.js';
import { h, clear, toast } from './ui.js';
import { shell } from './shell.js';
import { fmtDate, stateWord } from './fm.js';
import { openDeviceById } from './palette.js';

// ACTIVITY: the structured audit log (what changed, when, on which device). Secrets are redacted centrally
// before anything is written; this page only reads.
const PAGE = 100;

export const activityPage = {
  id: 'activity', label: 'Activity',
  entries: [], done: false,
  async render(root) {
    this.entries = []; this.done = false; this.action = ''; this.q = '';
    shell.setPage({ title: 'Activity', search: { placeholder: 'Filter activity…', onInput: (v) => { this.q = v.trim().toLowerCase(); this.draw(); } } });
    this.sel = h('select', { class: 'fsel', 'aria-label': 'Event type', onchange: (e) => { this.action = e.target.value; this.reload(); } }, h('option', { value: '', text: 'All events' }));
    this.tbody = h('tbody'); this.more = h('div'); this.empty = h('div');
    root.append(h('div', { class: 'filters' }, this.sel, h('span', { class: 'spacer' }), h('button', { class: 'btn small quiet', type: 'button', text: 'Refresh', onclick: () => this.reload() })),
      h('table', { class: 'grid' }, h('thead', null, h('tr', null, ['When', 'Event', 'Device', 'Detail'].map((t) => h('th', { text: t })))), this.tbody), this.more, this.empty);
    await this.reload();
  },
  async load(before) {
    const qs = new URLSearchParams({ limit: String(PAGE) });
    if (this.action) qs.set('action', this.action);
    if (before) qs.set('before_id', String(before));
    const r = await api.get(`/audit?${qs}`);
    return r.entries;
  },
  async reload() {
    try { this.entries = await this.load(); this.done = this.entries.length < PAGE; } catch (e) { toast(e.message, 'error'); return; }
    this.fillTypes(); this.draw();
  },
  fillTypes() {
    const have = new Set([...this.sel.options].map((o) => o.value));
    [...new Set(this.entries.map((e) => e.action))].sort().forEach((a) => { if (!have.has(a)) this.sel.append(h('option', { value: a, text: stateWord(a) })); });
    this.sel.value = this.action;
  },
  summary(d) {
    return Object.entries(d || {}).filter(([, v]) => v !== null && v !== '' && v !== undefined).map(([k, v]) => `${k.replace(/_/g, ' ')}: ${typeof v === 'object' ? JSON.stringify(v) : v}`).join(' · ');
  },
  draw() {
    const list = this.entries.filter((e) => !this.q || `${e.action} ${e.device_name || ''} ${this.summary(e.detail)}`.toLowerCase().includes(this.q));
    shell.setMeta(`${list.length} event${list.length === 1 ? '' : 's'}`);
    this.tbody.replaceChildren(...list.map((e) => h('tr', null,
      h('td', { class: 'dim', style: { whiteSpace: 'nowrap' }, text: fmtDate(e.ts) || 'UNKNOWN' }), h('td', { text: stateWord(e.action) }),
      h('td', null, e.device_id && e.device_name ? h('a', { href: '#/fleet', onclick: (ev) => { ev.preventDefault(); openDeviceById(e.device_id); }, text: e.device_name }) : h('span', { class: 'faint', text: e.device_name || '—' })),
      h('td', { class: 'dim', style: { whiteSpace: 'normal', fontSize: '12px' }, text: this.summary(e.detail) }))));
    clear(this.more); clear(this.empty);
    if (!this.done) this.more.append(h('div', { style: { padding: '10px 0', textAlign: 'center' } }, h('button', { class: 'btn small', type: 'button', text: 'Show older', onclick: async () => {
      try { const older = await this.load(this.entries[this.entries.length - 1].id); this.entries.push(...older); this.done = older.length < PAGE; this.fillTypes(); this.draw(); } catch (e) { toast(e.message, 'error'); } } })));
    if (!list.length) this.empty.append(h('div', { class: 'empty' }, h('h3', { text: 'No activity recorded' }), h('p', { text: 'Changes to devices, locations, backups and similar actions appear here.' })));
  },
  cleanup() {},
};
