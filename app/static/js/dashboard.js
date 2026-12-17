import { api } from './api.js';
import { h, clear } from './ui.js';
import { state, on } from './state.js';
import { shell, cmdButton } from './shell.js';
import { openAddDevice } from './adddevice.js';
import { quickActionsSection } from './quickactions.js';
import { fmtDate, stateWord, healthCell, simBadge } from './fm.js';
import { openDeviceById } from './palette.js';
import { toggleNotifications } from './notifications.js';

// OVERVIEW: an operational fleet-health screen. Counts, what needs attention, and recent changes.
// No decorative graphs: every number is a count the operator can act on, and every row opens something.
const stat = (label, value, cls = '', href) => {
  const el = h('div', { class: `ov-stat ${cls}`, style: href ? { cursor: 'pointer' } : null, onclick: href ? () => { location.hash = href; } : null }, h('b', { text: String(value) }), h('span', { text: label }));
  return el;
};
const row = (label, value, href) => h('div', { class: 'kvrow', style: href ? { cursor: 'pointer' } : null, onclick: href ? () => { location.hash = href; } : null }, h('span', { text: label }), h('b', { text: String(value) }));

export const dashboardPage = {
  id: 'dashboard', label: 'Overview',
  render(root) {
    shell.setPage({ title: 'Overview', actions: [
      cmdButton({ label: 'Find devices', icon: 'discovery', onclick: () => { location.hash = '#/discovery'; } }),
      cmdButton({ label: 'Add device', icon: 'plus', primary: true, onclick: () => openAddDevice() })] });
    this.banner = h('div'); this.stats = h('div', { class: 'ov-stats' }); this.issues = h('div'); this.side = h('div'); this.recent = h('div');
    this.qa = quickActionsSection();
    root.append(this.banner, this.stats,
      h('div', { class: 'ov-cols', style: { gridTemplateColumns: 'minmax(0, 1.5fr) minmax(0, 1fr)' } },
        h('div', null, h('h3', { class: 'section-title', text: 'Needs attention' }), this.issues),
        h('div', null, this.side)),
      h('div', { class: 'panel' }, h('h3', { class: 'section-title', text: 'Recent activity' }), this.recent),
      this.qa.el);
    this.offs = [on('devices', () => this.load()), on('groups', () => this.qa.draw()), on('favourites', () => this.qa.draw())];
    this.load(); this.timer = setInterval(() => this.load(), 8000);
  },
  async load() {
    let o, audit = [];
    try { [o, audit] = await Promise.all([api.get('/overview'), api.get('/audit?limit=8').then((r) => r.entries).catch(() => [])]); } catch (e) { return; }
    if (!this.stats.isConnected) return;
    this.draw(o, audit);
  },
  draw(o, audit) {
    shell.setMeta(`${o.devices} device${o.devices === 1 ? '' : 's'}`);
    clear(this.banner);
    if (state.status && state.status.demo_mode) this.banner.append(h('div', { class: 'banner' }, h('span', null, h('b', { text: 'Demo mode. ' }), 'Devices marked SIMULATED are not real and never contact a physical device.')));
    clear(this.stats).append(
      stat('Devices', o.devices, '', '#/fleet'), stat('Online', o.online, o.online ? 'green' : ''), stat('Offline', o.offline, o.offline ? 'red' : ''),
      stat('Maintenance', o.maintenance), stat('Requires attention', o.requires_attention, o.requires_attention ? 'amber' : ''),
      stat('Commissioned', `${o.commissioned} / ${o.devices}`, '', '#/commissioning'));
    clear(this.issues);
    if (!o.devices) {
      this.issues.append(h('div', { class: 'empty' }, h('h3', { text: 'No devices in the fleet yet' }), h('p', { text: 'Find the devices on your network and choose which ones belong in the fleet.' }), h('a', { class: 'btn primary', href: '#/discovery', text: 'Find devices', style: { textDecoration: 'none' } })));
    } else if (!o.recent_issues.length) {
      this.issues.append(h('div', { class: 'faint', style: { padding: '8px 0' }, text: 'Nothing needs attention. Every device is healthy, in maintenance, or not yet verified.' }));
    } else {
      o.recent_issues.forEach((i) => this.issues.append(h('div', { class: 'issue', tabindex: 0, title: 'Open device', onclick: () => openDeviceById(i.id), onkeydown: (e) => { if (e.key === 'Enter') openDeviceById(i.id); } },
        healthCell({ health: { state: i.state, reasons: i.reasons } }), h('span', { text: i.name }), h('span', { class: 'dim why', text: [i.reasons.join('; '), i.location].filter(Boolean).join(' · ') }), h('span', { class: 'faint', text: i.seen_text }))));
      if (o.requires_attention > o.recent_issues.length) this.issues.append(h('a', { href: '#/fleet', class: 'faint', style: { display: 'block', padding: '8px 0', fontSize: '12px' }, text: `${o.requires_attention - o.recent_issues.length} more in Devices` }));
    }
    clear(this.side);
    this.side.append(h('h3', { class: 'section-title', text: 'Platforms' }),
      ...Object.entries(o.platforms).map(([k, p]) => row(p.label, `${p.total} · ${p.online} online${p.offline ? ` · ${p.offline} offline` : ''}`)),
      h('h3', { class: 'section-title', text: 'Provisioning', style: { marginTop: '18px' } }),
      (o.app_readiness && o.app_readiness.assigned) ? h('div', null, row('Verified', `${o.app_readiness.verified} / ${o.app_readiness.assigned}`, '#/applications/readiness'),
        row('Expected, not verified', o.app_readiness.expected, '#/applications/readiness'), row('Need attention', o.app_readiness.attention, '#/applications/readiness'))
        : Object.keys(o.provisioning.counts).length ? h('div', null, Object.entries(o.provisioning.counts).map(([k, n]) => row(stateWord(k), n, '#/applications'))) : h('div', { class: 'faint', text: 'No streaming accounts assigned yet.' }),
      h('h3', { class: 'section-title', text: 'Housekeeping', style: { marginTop: '18px' } }),
      row('Without a location', o.unassigned_location, '#/locations'), row('Not commissioned', o.not_commissioned, '#/commissioning'),
      h('div', { class: 'kvrow', style: { cursor: 'pointer' }, onclick: toggleNotifications }, h('span', { text: 'Unread notifications' }), h('b', { text: String(o.unread_notifications) })));
    clear(this.recent);
    if (!audit.length) this.recent.append(h('div', { class: 'faint', text: 'No activity recorded yet.' }));
    else { audit.forEach((a) => this.recent.append(h('div', { class: 'kvrow' }, h('span', null, stateWord(a.action), a.device_name ? h('span', { class: 'dim', text: `  ${a.device_name}` }) : null), h('span', { class: 'faint', text: fmtDate(a.ts) || '' })))); this.recent.append(h('a', { href: '#/activity', class: 'faint', style: { display: 'block', padding: '6px 0', fontSize: '12px' }, text: 'Open Activity' })); }
  },
  cleanup() { (this.offs || []).forEach((f) => f()); clearInterval(this.timer); },
};
