import { api } from './api.js';
import { h, clear, toast, openModal, busy, statusLine, statusColor, timeAgo, platformName, kv } from './ui.js';
import { icon } from './icons.js';
import { state, deviceById, hasCap, on, loadDevices } from './state.js';
import { createRemote } from './remote.js';
import { createTextPanel } from './textinput.js';
import { pairState, needsPairing, pairDevice, rePair, forgetPairing } from './pairstate.js';
import { connBadge } from './conn.js';
import { launchApp } from './launch.js';
import { healthPanel } from './health.js';
import { closeOperation, appTarget } from './operations.js';
import { openDeviceModal } from './devicemodal.js';
import { openPairModal } from './pairing.js';
import { diagnosticsPage } from './diagnostics.js';
import { unk, healthCell, simBadge, tagChips, fmtDate, capNote, capSupported, askText } from './fm.js';
import { openReplace } from './replace.js';
import { startCommissioning } from './commissioning.js';
import { createDeviceApps } from './appshared.js';

// DEVICE DRAWER: slides in from the right over the Devices table. One drawer, one device.
let D = null;   // { id, el, remote, timer, off, info, onClose }

export function drawerDeviceId() { return D ? D.id : null; }

export function closeDrawer(keepLayout = false) {
  if (!D) return;
  const d = D; D = null;
  clearInterval(d.timer); clearInterval(d.timer2); d.off.forEach((f) => f()); if (d.dapps) d.dapps.destroy(); d.remote.destroy(); if (d.text) d.text.destroy();
  if (!keepLayout) document.body.classList.remove('drawer-on');
  d.el.classList.remove('open');
  document.removeEventListener('keydown', d.onKey);
  setTimeout(() => d.el.remove(), 240);
  if (d.onClose) d.onClose();
}

function connectionDialog(deviceId) {
  const body = h('div', { class: 'conn-body' });
  const m = openModal({ title: 'Connection', name: (deviceById(deviceId) || {}).room_name, sub: (deviceById(deviceId) || {}).ip, body: [body],
    footer: [h('button', { class: 'btn quiet', type: 'button', text: 'Close', onclick: () => m.close() })] });
  let view = null;
  async function load() {
    try { view = (await api.get(`/devices/${deviceId}/connection`)).connection; } catch (e) { view = null; body.textContent = e.message; return; }
    draw();
  }
  function act(name) {
    return (e) => busy(e.currentTarget, async () => {
      try { view = (await api.post(`/devices/${deviceId}/connection/${name}`)).connection; toast({ connect: 'Connected', disconnect: 'Disconnected', reconnect: 'Reconnected' }[name], 'ok'); }
      catch (err) { view = (err.data && err.data.connection) || view; toast(err.message, 'error', 5000); }
      draw();
    });
  }
  function draw() {
    clear(body);
    if (!view) return;
    body.append(h('div', { class: 'dl-wrap' }, h('dl', { class: 'dl' },
      h('dt', { text: 'State' }), h('dd', null, connBadge(view.state)),
      h('dt', { text: 'Latency' }), h('dd', { text: view.last_latency_ms != null ? `${view.last_latency_ms} ms last · ${view.average_latency_ms} ms average (${view.samples} samples)` : '—' }),
      h('dt', { text: 'Connection age' }), h('dd', { text: view.connection_age_s != null ? `${view.connection_age_s} s` : '—' }),
      h('dt', { text: 'Commands' }), h('dd', { text: `${view.commands_ok} ok · ${view.commands_failed} failed` }),
      h('dt', { text: 'Last error' }), h('dd', { text: view.last_error || 'None', class: view.last_error ? '' : 'faint' }))),
    h('div', { class: 'toolbar', style: { marginTop: '14px', marginBottom: 0 } },
      h('button', { class: 'btn', type: 'button', text: 'Connect', onclick: act('connect') }),
      h('button', { class: 'btn', type: 'button', text: 'Reconnect', onclick: act('reconnect') }),
      h('button', { class: 'btn danger', type: 'button', text: 'Disconnect', onclick: act('disconnect') })));
  }
  load();
}

// Application shortcuts: the operator sees "Netflix"; the technical identifier is only under Advanced.
function appsSection(d) {
  const droid = d.provider === 'ANDROID_TV';
  if (!hasCap(d, 'APP_LAUNCH')) return h('div', { class: 'faint', text: capNote(d, 'APP_LAUNCH') || 'Not supported by this provider.' });
  if (!state.favourites.length) return h('div', { class: 'faint', text: 'No applications yet. Add some under Applications.' });
  const box = h('div', { class: 'app-chips' });
  state.favourites.forEach((f) => { const target = appTarget(f, d);
    box.append(h('button', { class: 'btn small', type: 'button', text: f.name, disabled: !target, title: target ? '' : `${f.name} has no ${droid ? 'Google TV' : 'Apple TV'} mapping`,
      onclick: (e) => busy(e.currentTarget, () => launchApp([d.id], target, f.name)) })); });
  const adv = h('details', { class: 'adv' }, h('summary', { text: 'Advanced: technical identifiers' }),
    h('dl', { class: 'dl' }, state.favourites.flatMap((f) => [h('dt', { text: f.name }), h('dd', { class: 'mono sm', text: appTarget(f, d) || 'Not mapped' })])));
  return h('div', null, box, adv);
}

export function openDrawer(deviceId, { onClose } = {}) {
  if (D && D.id === deviceId) return;
  closeOperation(true);
  if (D) { D.onClose = null; closeDrawer(true); }
  const d0 = deviceById(deviceId);
  if (!d0) return;
  const root = document.getElementById('drawer-root');
  const head = h('div', { class: 'drawer-head' });
  const pairBox = h('div', { class: 'dsec pair-top' });
  const info = h('div', { class: 'dsec' });
  const maintBox = h('div', { class: 'dsec' });
  const more = h('div', { class: 'dsec' });
  const apps = h('div', { class: 'dsec' });
  const dapps = createDeviceApps(deviceId);
  const streaming = h('div', { class: 'dsec' }, h('h3', { text: 'Streaming accounts' }), dapps.el);
  const foot = h('div', { class: 'drawer-foot' });
  const health = healthPanel(deviceId);
  const remote = createRemote({ getTargets: () => [deviceId], autoCheckPower: false });
  const text = createTextPanel({ getTargets: () => [deviceId] });
  const el = h('aside', { class: 'drawer', role: 'dialog', 'aria-label': 'Device details' },
    head,
    h('div', { class: 'drawer-body' }, pairBox, info, maintBox,
      h('div', { class: 'dsec' }, h('h3', { text: 'Remote' }), remote.el),
      h('div', { class: 'dsec' }, text.el),
      apps, streaming,
      h('div', { class: 'dsec' }, h('h3', { text: 'Health' }), health.el), more),
    foot);
  const conn = h('span');
  const onKey = (e) => { if (e.key === 'Escape' && !document.querySelector('.modal-back')) closeDrawer(); };
  D = { id: deviceId, el, remote, text, dapps, info, onClose, onKey };
  document.addEventListener('keydown', onKey);

  function draw() {
    const d = deviceById(deviceId);
    if (!d) { closeDrawer(); return; }
    const droid = d.provider === 'ANDROID_TV';
    const paired = droid ? d.paired : d.companion_paired;
    clear(head);
    head.append(
      h('div', { style: { minWidth: 0, flex: 1 } }, h('h2', { text: d.room_name, title: d.room_name }, ), simBadge(d), h('div', { class: 'sub', text: [platformName(d.provider), d.model && d.model !== platformName(d.provider) ? d.model : null].filter(Boolean).join(' · ') })),
      h('button', { class: 'btn quiet icon', type: 'button', 'aria-label': 'Close', title: 'Close (Esc)', onclick: closeDrawer }, icon('close', 15)));
    clear(pairBox);
    const ps = pairState(d);
    const row = h('div', { class: 'pair-top-row' }, h('div', null, h('div', { class: 'tx-k', text: 'Pairing' }),
      statusLine(ps.key === 'PAIRED' ? 'green' : ps.key === 'UNKNOWN' ? 'grey' : 'amber', ps.key === 'PAIRED' ? 'Paired' : ps.label.replace(/^./, (c) => c.toUpperCase()))));
    if (needsPairing(d)) row.append(h('button', { class: 'btn primary', type: 'button', text: 'Pair device', onclick: () => pairDevice(d) }));
    else if (ps.key === 'PAIRED') {
      const menu = h('div', { class: 'pair-menu hidden' },
        h('button', { class: 'btn small quiet', type: 'button', text: 'Re-pair', onclick: () => { menu.classList.add('hidden'); rePair(d); } }),
        h('button', { class: 'btn small quiet', type: 'button', text: 'Forget pairing', onclick: () => { menu.classList.add('hidden'); forgetPairing(d); } }));
      row.append(h('div', { class: 'pair-more' }, h('button', { class: 'btn small quiet icon', type: 'button', 'aria-label': 'Pairing options', title: 'Pairing options', text: '⋯', onclick: () => menu.classList.toggle('hidden') }), menu));
    }
    pairBox.append(row, ps.detail && ps.key !== 'PAIRED' ? h('div', { class: 'snote', text: ps.detail }) : null);
    clear(info);
    const maint = d.maintenance && d.maintenance.enabled;
    const U = (v, mono) => (v === null || v === undefined || v === '' ? h('span', { class: 'faint', text: 'UNKNOWN' }) : mono ? h('span', { class: 'mono', text: String(v) }) : String(v));
    info.append(h('dl', { class: 'dl' },
      h('dt', { text: 'State' }), h('dd', null, d.status === 'online' ? statusLine('green', 'Online') : d.status === 'offline' ? statusLine('red', 'Offline') : statusLine('grey', 'Unknown')),
      h('dt', { text: 'Health' }), h('dd', null, healthCell(d), d.health && d.health.reasons.length ? h('div', { class: 'snote', text: d.health.reasons.join('; ') }) : null),
      h('dt', { text: 'Connection' }), h('dd', null, conn),
      h('dt', { text: 'Location' }), h('dd', null, U(d.location_path)),
      h('dt', { text: 'Address' }), h('dd', null, U(d.ip, true)),
      h('dt', { text: 'Model' }), h('dd', null, U(d.model && d.model !== platformName(d.provider) ? d.model : d.model)),
      h('dt', { text: 'Serial number' }), h('dd', null, U(d.serial, true)),
      h('dt', { text: 'MAC address' }), h('dd', null, U(d.mac, true)),
      h('dt', { text: 'Hostname' }), h('dd', null, U(d.hostname, true)),
      h('dt', { text: droid ? 'Android' : 'tvOS' }), h('dd', null, U(d.tvos_version)),
      h('dt', { text: 'Groups' }), h('dd', null, (d.groups || []).length ? h('span', { class: 'chips' }, d.groups.map((g) => h('span', { class: 'badge group', text: g.name }))) : h('span', { class: 'faint', text: 'None' })),
      h('dt', { text: 'Tags' }), h('dd', null, tagChips(d.tags)),
      h('dt', { text: 'Current app' }), h('dd', { text: d.current_app || (hasCap(d, 'CURRENT_APP') ? '—' : 'Not reported'), class: d.current_app ? '' : 'faint', title: d.current_app ? '' : (capNote(d, 'CURRENT_APP') || 'tvOS does not report the foreground app over a Companion connection.') }),
      h('dt', { text: 'Installed' }), h('dd', null, U(fmtDate(d.install_date))),
      h('dt', { text: 'Commissioned' }), h('dd', null, d.commission_status === 'COMMISSIONED' ? U(fmtDate(d.commission_date)) : h('span', { class: 'faint', text: d.commission_status === 'IN_PROGRESS' ? 'In progress' : 'Not commissioned' })),
      h('dt', { text: 'Last seen' }), h('dd', null, d.last_seen ? timeAgo(d.last_seen) : h('span', { class: 'faint', text: 'UNKNOWN' })),
      h('dt', { text: 'Last connected' }), h('dd', null, d.last_connected ? timeAgo(d.last_connected) : h('span', { class: 'faint', text: 'UNKNOWN' })),
      h('dt', { text: 'Last command' }), h('dd', null, d.last_command_at ? timeAgo(d.last_command_at) : h('span', { class: 'faint', text: 'UNKNOWN' })),
      h('dt', { text: 'Notes' }), h('dd', null, d.notes ? h('span', { text: d.notes, style: { whiteSpace: 'pre-wrap' } }) : h('span', { class: 'faint', text: 'UNKNOWN' })),
      d.replaced_by_device_id || d.replacement_of_device_id ? [h('dt', { text: 'Replacement' }), h('dd', { class: 'dim', text: d.replaced_by_device_id ? 'This device has been replaced' : 'This device replaced an earlier unit' })] : null));
    clear(maintBox);
    maintBox.append(h('div', { class: 'toolbar', style: { marginBottom: 0 } },
      maint ? h('span', { class: 'badge blue', text: `In maintenance${d.maintenance.reason ? `: ${d.maintenance.reason}` : ''}` }) : h('span', { class: 'faint', text: 'Not in maintenance' }),
      h('span', { class: 'spacer' }),
      h('button', { class: 'btn small', type: 'button', text: maint ? 'End maintenance' : 'Start maintenance', onclick: async () => {
        let reason = '';
        if (!maint) { reason = await askText({ title: 'Start maintenance', label: 'Reason (shown to other operators)', confirm: 'Start maintenance', max: 200 }); if (!reason) return; }
        try { await api.post(`/devices/${deviceId}/maintenance`, { enabled: !maint, reason }); await loadDevices(); loadMore(); } catch (e) { toast(e.message, 'error'); }
      } })));
    clear(apps); apps.append(h('h3', { text: 'Applications' }), appsSection(d));
    clear(foot);
    foot.append(
      h('button', { class: 'btn small', type: 'button', title: 'Drop and re-establish the control connection', onclick: (e) => busy(e.currentTarget, async () => {
        try { const r = await api.post(`/devices/${deviceId}/connection/reconnect`); toast(r.ok ? 'Reconnected' : r.message, r.ok ? 'ok' : 'error'); } catch (err) { toast(err.message, 'error', 5000); }
        pollConn();
      }) }, icon('refresh', 13), 'Reconnect'),
      h('button', { class: 'btn small', type: 'button', onclick: () => connectionDialog(deviceId) }, icon('link', 13), 'Connection'),
      h('button', { class: 'btn small', type: 'button', onclick: () => openDeviceModal(deviceId) }, icon('edit', 13), 'Edit'),
      d.commission_status !== 'COMMISSIONED' ? h('button', { class: 'btn small', type: 'button', title: 'Start a commissioning session for this device', onclick: () => startCommissioning([deviceId]) }, 'Commission') : null,
      h('button', { class: 'btn small', type: 'button', title: 'Replace this unit with another device', onclick: () => openReplace(deviceId) }, 'Replace'),
      h('span', { class: 'spacer' }),
      h('a', { class: 'btn small quiet', href: '#/diagnostics', title: 'Network checks, keyboard tests and the activity log', onclick: () => { diagnosticsPage.deviceId = deviceId; }, style: { textDecoration: 'none' } }, 'Diagnostics'));
  }
  async function loadMore() {
    let r;
    try { r = await api.get(`/devices/${deviceId}/detail`); } catch (e) { return; }
    if (!D || D.id !== deviceId) return;
    const st = r.stats, nw = r.network;
    const row = (k, v) => [h('dt', { text: k }), h('dd', null, v === null || v === undefined || v === '' ? h('span', { class: 'faint', text: 'UNKNOWN' }) : String(v))];
    clear(more);
    more.append(h('h3', { text: 'Network' }), h('dl', { class: 'dl' }, row('Subnet', nw.subnet), row('Network', nw.network), row('Found by', nw.discovery_method.replace(/_/g, ' ').toLowerCase().replace(/^./, (c) => c.toUpperCase())), row('Last discovery', nw.last_discovery_at ? timeAgo(nw.last_discovery_at) : null)),
      h('h3', { text: 'Commands', style: { marginTop: '14px' } }), st.samples
        ? h('dl', { class: 'dl' }, row('Success rate', st.success_rate != null ? `${st.success_rate}% of last ${st.samples}` : null), row('Last latency', st.last_latency_ms != null ? `${st.last_latency_ms} ms` : null), row('Average latency', st.average_latency_ms != null ? `${st.average_latency_ms} ms` : null), row('Failures in a row', st.consecutive_failures), row('Reconnects', st.reconnect_count), row('Last error', st.last_error_code))
        : h('div', { class: 'faint', text: 'No commands recorded yet.' }),
      h('h3', { text: 'Recent activity', style: { marginTop: '14px' } }),
      r.activity.length ? h('div', null, r.activity.slice(0, 8).map((a) => h('div', { class: 'kvrow' }, h('span', { text: a.action.replace(/_/g, ' ').toLowerCase().replace(/^./, (c) => c.toUpperCase()) }), h('span', { class: 'faint', text: timeAgo(a.ts) })))) : h('div', { class: 'faint', text: 'Nothing recorded yet.' }),
      r.activity.length ? h('a', { href: '#/activity', class: 'faint', style: { fontSize: '12px', display: 'block', marginTop: '6px' }, text: 'Open Activity' }) : null);
  }
  async function pollConn() {
    try {
      const v = (await api.get(`/connections?ids=${deviceId}`)).connections[deviceId];
      if (!v || !D || D.id !== deviceId) return;
      clear(conn); conn.append(connBadge(v.state));
      const l = v.last_latency_ms ?? v.average_latency_ms;
      if (l != null && v.state === 'CONNECTED') conn.append(h('span', { class: 'lat', text: ` · ${l} ms` }));
    } catch (e) { /* leave */ }
  }
  draw(); pollConn(); loadMore();
  // the drawer's body is rebuilt on device refreshes, but the remote (and its connection) stays
  D.off = [on('devices', () => { draw(); dapps.refresh(); }), on('groups', draw), on('favourites', draw)];
  D.timer2 = setInterval(loadMore, 15000);
  D.timer = setInterval(pollConn, 3000);
  root.append(el);
  document.body.classList.add('drawer-on');
  requestAnimationFrame(() => requestAnimationFrame(() => el.classList.add('open')));
}
