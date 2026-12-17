import { api } from './api.js';
import { h, openModal, toast } from './ui.js';
import { unk } from './fm.js';
import { timeAgo } from './ui.js';

// NETWORK INVENTORY: what the controller knows about every fleet device's place on the network. Facts come
// from discovery and the device itself; anything not reported is shown as UNKNOWN, never guessed.
const METHOD = { MDNS: 'Bonjour (mDNS)', NETWORK_SCAN: 'Network scan', MANUAL_IP: 'Entered by IP', KNOWN_DEVICE_REFRESH: 'Known-device refresh', UNKNOWN: 'UNKNOWN' };
export async function openNetworkInventory() {
  let rows;
  try { rows = (await api.get('/network-inventory')).devices; } catch (e) { toast(e.message, 'error'); return; }
  const m = openModal({ title: 'Network inventory', name: `${rows.length} devices`, wide: true,
    body: [h('div', { class: 'tbl-wrap', style: { maxHeight: '60vh' } }, h('table', { class: 'grid' },
      h('thead', null, h('tr', null, ['Device', 'IP address', 'MAC address', 'Hostname', 'Subnet', 'Found by', 'Last discovery'].map((t) => h('th', { text: t })))),
      h('tbody', null, rows.map((r) => h('tr', null, h('td', { text: r.name }), h('td', { class: 'addr', text: r.ip }), h('td', null, unk(r.mac)), h('td', null, unk(r.hostname)),
        h('td', null, unk(r.subnet ? `${r.subnet}${r.network ? ` (${r.network})` : ''}` : null)), h('td', { text: METHOD[r.discovery_method] || r.discovery_method }), h('td', { class: 'dim', text: r.last_discovery_at ? timeAgo(r.last_discovery_at) : 'UNKNOWN' }))))))],
    footer: [h('button', { class: 'btn quiet', type: 'button', text: 'Close', onclick: () => m.close() })] });
}
