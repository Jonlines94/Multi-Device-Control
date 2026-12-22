import { api } from './api.js';
import { h, clear, toast, busy, kv, timeAgo, statusLine, statusColor, platformBadge, platformName } from './ui.js';
import { shell } from './shell.js';
import { state, on, replaceDevices, deviceById, hasCap } from './state.js';
import { renderNetCheck } from './netcheck.js';
import { connBadge, timingLine } from './conn.js';
import { createRemoteTest } from './remotetest.js';
import { createKeyboardTest } from './keyboardtest.js';
import { createImeTest } from './imetest.js';
import { createTransportTest } from './transporttest.js';
import { createProvDiag } from './provdiag.js';

// DIAGNOSTICS: what used to need the CLI. Same backend services, with a live console.
export const diagnosticsPage = {
  id: 'diagnostics', label: 'Diagnostics',
  deviceId: null,
  snapshot: null,
  after: 0,
  render(root) {
    if (!deviceById(this.deviceId)) this.deviceId = (state.devices[0] || {}).id || null;
    this._selSig = null;
    this.select = h('select', { 'aria-label': 'Device', onchange: (e) => { this.deviceId = Number(e.target.value); this.snapshot = null; this.conn = null; this.remoteTest.reset(); this.keyboardTest.reset(); this.imeTest.reset(); this.transportTest.reset(); this.prov.reset(); if (this.provOpen) this.prov.load(); this.renderBody(); this.pollConn(); } });
    this.body = h('div');
    this.connBox = h('div');
    this.conn = null;
    this.remoteTest = createRemoteTest({ getDevice: () => deviceById(this.deviceId) });
    this.keyboardTest = createKeyboardTest({ getDevice: () => deviceById(this.deviceId) });
    this.imeTest = createImeTest({ getDevice: () => deviceById(this.deviceId) });
    this.transportTest = createTransportTest({ getDevice: () => deviceById(this.deviceId) });
    this.prov = createProvDiag({ getDevice: () => deviceById(this.deviceId) });
    this.provOpen = false;
    this.console = h('div', { class: 'console', role: 'log', 'aria-live': 'off' });
    this.following = true;
    this.console.addEventListener('scroll', () => { const c = this.console; this.following = c.scrollHeight - c.scrollTop - c.clientHeight < 30; });
    this.netBox = h('div');
    this.ipInput = h('input', { type: 'text', placeholder: 'any device address, e.g. 192.168.1.50', autocomplete: 'off', 'aria-label': 'Address to check', style: { minWidth: '340px' } });
    this.ipInput.addEventListener('keydown', (e) => { if (e.key === 'Enter') this.netCheck(this.ipBtn, this.ipInput.value.trim(), false); });
    this.ipBtn = h('button', { class: 'btn primary', type: 'button', text: 'Check network', onclick: (e) => this.netCheck(e.currentTarget, this.ipInput.value.trim(), false) });
    shell.setPage({ title: 'Diagnostics', actions: [h('span', { class: 'faint', text: 'Device' }), this.select] });
    root.append(
      h('div', { class: 'panel' }, h('h3', { class: 'section-title', text: 'Network check' }),
        h('div', { class: 'page-note', style: { marginBottom: '10px' }, text: 'Explains how far an address gets: reachable, identified, paired, controllable – and why it stops. Works for any address, in the fleet or not.' }),
        h('div', { class: 'inline-form' }, this.ipInput, this.ipBtn), this.netBox),
      h('div', { class: 'page-note', style: { marginTop: '14px' }, text: 'Credentials and typed text are never shown here.' }),
      this.body,
      h('div', { class: 'panel', id: 'prov-diag' }, h('div', { class: 'toolbar' }, h('h3', { class: 'section-title', text: 'Provisioning diagnostics', style: { margin: 0 } }), h('span', { class: 'spacer' }),
        h('button', { class: 'btn small', type: 'button', text: 'Open', onclick: (e) => { this.provOpen = !this.provOpen; e.currentTarget.textContent = this.provOpen ? 'Hide' : 'Open'; this.prov.el.hidden = !this.provOpen; if (this.provOpen) this.prov.load(); } })),
        h('div', { class: 'page-note' }, 'Research tooling for application provisioning: what each device can report, text-entry tests and the Netflix test.'), this.prov.el),
      h('div', { class: 'panel' }, h('div', { class: 'toolbar', style: { marginBottom: '10px' } },
        h('h3', { class: 'section-title', text: 'Diagnostic console', style: { margin: 0 } }), h('span', { class: 'spacer' }),
        h('button', { class: 'btn small quiet', type: 'button', text: 'Clear', onclick: () => clear(this.console) })), this.console));
    this.prov.el.hidden = true;
    this.fillSelect();
    this.renderBody();
    this.pollConsole();
    this.pollConn();
    this.timer = setInterval(() => { this.pollConsole(); this.pollConn(); }, 1500);
    this.off = on('devices', () => { this.fillSelect(); });
  },
  async pollConn() {
    const d = deviceById(this.deviceId);
    if (!d || !this.connBox || !this.connBox.isConnected) return;
    try {
      this.conn = (await api.get(`/devices/${d.id}/connection`)).connection;
      this.renderConn();
    } catch (e) { /* ignore */ }
  },
  renderConn() {
    const c = this.conn;
    const d = deviceById(this.deviceId);
    clear(this.connBox);
    if (!d || !c) return;
    const age = c.connection_age_s === null || c.connection_age_s === undefined ? '—' : c.connection_age_s < 120 ? `${c.connection_age_s} s` : `${Math.round(c.connection_age_s / 60)} min`;
    const lat = (v) => (v === null || v === undefined ? '—' : `${v} ms`);
    const act = (label, action) => h('button', { class: 'btn small' + (action === 'connect' ? ' primary' : ''), type: 'button', text: label, onclick: (e) => busy(e.currentTarget, async () => {
      try {
        const r = await api.post(`/devices/${d.id}/connection/${action}`);
        toast(`${label}: ${r.message}${r.elapsed_ms !== undefined ? ` (${r.elapsed_ms} ms)` : ''}`, 'ok');
      } catch (err) { toast(`${label}: ${err.message}`, 'error', 5000); }
      await this.pollConn(); this.pollConsole();
    }) });
    this.connBox.append(
      h('div', { class: 'conn-grid' },
        h('div', null, h('div', { class: 'kv-label', text: 'Connection State' }), connBadge(c.state)),
        kv('Connection Age', age), kv('Last Command', c.last_command ? c.last_command.replace('remote.', '').toUpperCase() : '—'),
        kv('Last Command Latency', lat(c.last_latency_ms)), kv('Average Command Latency', c.samples ? `${lat(c.average_latency_ms)}  (${c.samples} samples)` : '—'),
        kv('Reconnect Count', `${c.reconnects}  (${c.connects} connections made)`), kv('Last Error', c.last_error || 'none'),
        kv('Commands OK / Failed', `${c.commands_ok} / ${c.commands_failed}`), kv('Idle Timeout', `${c.idle_timeout_s} s`)),
      c.last_timing && c.last_timing.total !== undefined ? h('div', { class: 'timing-line', text: `Last command: ${c.last_timing.connection === 'new' ? 'NEW connection' : 'reused connection'}${c.last_timing.retried ? ' (stale session replaced)' : ''} — ${timingLine(c.last_timing)}` }) : '',
      h('div', { class: 'toolbar', style: { marginTop: '14px' } }, act('CONNECT', 'connect'), act('DISCONNECT', 'disconnect'), act('RECONNECT', 'reconnect')));
  },
  async netCheck(btn, ip, connect) {
    if (!ip) { this.ipInput.focus(); return; }
    await busy(btn, async () => {
      clear(this.netBox);
      this.netBox.append(h('div', { class: 'notice info', text: 'Checking…' }));
      try {
        const r = await api.post('/diagnostics/ip', { ip, connect: !!connect });
        clear(this.netBox); this.netBox.append(renderNetCheck(r.diagnostics));
        await this.pollConsole();
        try { const d = await api.get('/devices'); replaceDevices(d.devices); } catch (e) { /* ignore */ }
      } catch (e) { clear(this.netBox); this.netBox.append(h('div', { class: 'notice error', text: e.message })); }
    });
  },
  fillSelect() {
    // 0.27.8: the fleet refresh fired this every few seconds, closing the open list and snapping back to the first
    // device, so another device could not be chosen. Rebuild only when the device list really changed, and never
    // while the list is in use.
    const sig = state.devices.map((d) => `${d.id}|${d.room_name}|${d.ip}`).join(';');
    if (sig === this._selSig && this.select.options.length) return;
    if (document.activeElement === this.select && this.select.options.length) return;
    this._selSig = sig;
    clear(this.select);
    if (!state.devices.length) { this.select.append(h('option', { value: '', text: 'No devices in fleet' })); return; }
    state.devices.forEach((d) => this.select.append(h('option', { value: d.id, text: `${d.room_name}  –  ${d.ip}`, selected: d.id === this.deviceId })));
    this.select.value = String(this.deviceId);
  },
  async pollConsole() {
    try {
      const data = await api.get(`/console?after=${this.after}`);
      data.lines.forEach((l) => {
        this.after = Math.max(this.after, l.id);
        this.console.append(h('div', { class: `l ${l.level}` },
          h('span', { class: 't', text: l.time }), l.device ? h('span', { class: 'd', text: `[${l.device}]` }) : null, h('span', { class: 'm', text: l.message })));
      });
      while (this.console.childElementCount > 500) this.console.firstChild.remove();
      if (data.lines.length && this.following) this.console.scrollTop = this.console.scrollHeight;
    } catch (e) { /* server briefly unreachable: header shows it */ }
  },
  say(message, level = 'info') {
    const t = new Date().toTimeString().slice(0, 8);
    this.console.append(h('div', { class: `l ${level}` }, h('span', { class: 't', text: t }), h('span', { class: 'm', text: message })));
    this.console.scrollTop = this.console.scrollHeight;
  },
  async act(btn, action, label) {
    const d = deviceById(this.deviceId);
    if (!d) { toast('No device selected', 'warn'); return; }
    await busy(btn, async () => {
      try {
        const r = await api.post(`/diagnostics/${d.id}/${action}`);
        if (r.snapshot) { this.snapshot = r.snapshot; }
        if (r.device) replaceDevices(state.devices.map((x) => (x.id === r.device.id ? r.device : x)));
        toast(`${label}: ${r.message}`, 'ok');
        if (action === 'apps' && r.apps) this.say(`Applications: ${r.apps.slice(0, 12).map((a) => a.name || a.bundle_id).join(', ')}${r.apps.length > 12 ? ' …' : ''}`, 'info');
        if (action === 'ping') this.say(`Scan ${r.scan_ms} ms · connect ${r.connect_ms} ms`, 'ok');
      } catch (e) { toast(`${label}: ${e.message}`, 'error', 5200); }
      await this.pollConsole();
      this.renderBody();
    });
  },
  renderBody() {
    clear(this.body);
    const d = deviceById(this.deviceId);
    if (!d) { this.body.append(h('div', { class: 'empty' }, h('h3', { text: 'No device selected' }), h('p', { text: 'Use Find devices on the Discovery page to add one.' }))); return; }
    const snap = this.snapshot;
    const dev = snap ? snap.device : null;
    const droid = d.provider === 'ANDROID_TV';
    const btn = (label, action, supported = true) => h('button', { class: 'btn', type: 'button', text: label, disabled: !supported,
      title: supported ? '' : 'Not supported on this device', onclick: (e) => this.act(e.currentTarget, action, label) });
    const protocols = droid
      ? [h('span', { class: 'badge ' + (d.paired ? 'green' : ''), text: 'Android TV Remote v2' + (d.paired ? ' ✓' : '') })]
      : (d.protocols || []).map((p) => h('span', { class: 'badge ' + (p.paired ? 'green' : ''), text: p.protocol + (p.paired ? ' ✓' : '') }));
    this.body.append(
      h('div', { class: 'panel' }, h('h3', { class: 'section-title', text: 'Device' }),
        h('div', { class: 'kv-grid' },
          kv('Device', d.room_name), h('div', null, h('div', { class: 'kv-label', text: 'Platform' }), platformBadge(d.provider)),
          kv('IP', d.ip, true), kv('Identifier', d.identifier, true), kv('Model', d.model),
          kv(droid ? 'Android version' : 'tvOS', d.tvos_version), droid ? null : kv('Build', (dev && dev.build) || d.build, true),
          h('div', null, h('div', { class: 'kv-label', text: 'Connection' }), statusLine(statusColor(d.status), (d.status || 'unknown').toUpperCase())),
          kv('Last Seen', timeAgo(d.last_seen)),
          h('div', null, h('div', { class: 'kv-label', text: 'Protocols' }), h('div', { class: 'chips' }, protocols)))),
      h('div', { class: 'panel' }, h('h3', { class: 'section-title', text: 'Connection diagnostics' }), this.connBox),
      this.remoteTest.el,
      droid ? this.imeTest.el : null,
      droid ? this.transportTest.el : null,
      hasCap(d, 'TEXT_INPUT') ? this.keyboardTest.el
        : h('div', { class: 'panel' }, h('h3', { class: 'section-title', text: 'Text input diagnostics' }),
          h('div', { class: 'faint', text: 'NOT SUPPORTED ON THIS DEVICE YET. Native text input for Google / Android TV is planned for a later phase.' })),
      h('div', { class: 'panel' }, h('h3', { class: 'section-title', text: 'Feature status' }),
        droid ? this.capabilityTable(d) : snap ? this.featureTable(snap) : h('div', { class: 'faint', text: 'Press Refresh info to connect and read the feature report from pyatv.' })),
      h('div', { class: 'panel' }, h('h3', { class: 'section-title', text: 'Tests' }),
        h('div', { class: 'btn-grid' }, h('button', { class: 'btn primary', type: 'button', text: 'Network check', onclick: (e) => this.netCheck(e.currentTarget, d.ip, false) }),
          h('button', { class: 'btn', type: 'button', text: 'Network check + connect test', onclick: (e) => this.netCheck(e.currentTarget, d.ip, true) }), btn('Ping/connect test', 'ping'), btn('Refresh info', 'refresh'), btn('Get applications', 'apps', hasCap(d, 'APP_LIST')),
          btn('Test home', 'home'), btn('Test Netflix launch', 'netflix-launch', hasCap(d, 'APP_LAUNCH')), btn('Check keyboard focus', 'keyboard-focus', hasCap(d, 'TEXT_INPUT'))),
        h('div', { class: 'page-note', style: { marginTop: '10px' }, text: `Test home${droid ? '' : ' and Test Netflix launch'} act on the real device.${droid ? ' Buttons that are greyed out are not supported on this platform in this build.' : ' A launch is only "accepted" – confirm on screen.'}` })));
    if (droid) { this.imeTest.start(); this.transportTest.load(); }
  },
  capabilityTable(d) {
    const NAMES = { REMOTE_CONTROL: 'Remote control', APP_LIST: 'Application list', APP_LAUNCH: 'Application launch', TEXT_INPUT: 'Text input', POWER_CONTROL: 'Power control', CURRENT_APP: 'Current application' };
    return h('div', { class: 'tbl-wrap' }, h('table', { class: 'tbl feat-table' },
      h('thead', null, h('tr', null, h('th', { text: 'Capability' }), h('th', { text: 'Status' }), h('th', { text: 'Detail' }))),
      h('tbody', null, Object.entries(d.capabilities || {}).map(([k, v]) => h('tr', null,
        h('td', { text: (NAMES[k] || k).toUpperCase(), style: { letterSpacing: '.1em', fontSize: '12px' } }),
        h('td', null, h('span', { class: `state ${v.supported ? 'SUPPORTED' : 'UNSUPPORTED'}`, text: v.supported ? 'Supported' : 'Not supported' })),
        h('td', { class: 'faint', style: { fontSize: '11.5px' }, text: v.note || '' }))))));
  },
  featureTable(snap) {
    const rows = [['Remote Control', snap.groups.find((g) => g.name === 'Remote Control')],
      ['Companion', { state: snap.companion }],
      ...snap.groups.filter((g) => g.name !== 'Remote Control').map((g) => [g.name, g])];
    return h('div', { class: 'tbl-wrap' }, h('table', { class: 'tbl feat-table' },
      h('thead', null, h('tr', null, h('th', { text: 'Feature' }), h('th', { text: 'Status' }), h('th', { text: 'pyatv detail' }))),
      h('tbody', null, rows.map(([name, g]) => h('tr', null,
        h('td', { text: name.toUpperCase(), style: { letterSpacing: '.1em', fontSize: '12px' } }),
        h('td', null, h('span', { class: `state ${String(g.state).replace(/ /g, '-')}`, text: g.state })),
        h('td', { class: 'faint', style: { fontSize: '11.5px' }, text: g.details ? Object.entries(g.details).map(([k, v]) => `${k}: ${v}`).join('  ·  ')
          : name === 'Companion' ? `Interfaces served by Companion: ${Object.entries(snap.interface_map).filter(([, v]) => v.includes('Companion')).map(([k]) => k).join(', ') || 'none'}` : '' }))))));
  },
  cleanup() { clearInterval(this.timer); if (this.off) this.off(); },
};
