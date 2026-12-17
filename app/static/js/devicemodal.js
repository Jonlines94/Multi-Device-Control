import { api } from './api.js';
import { platformBadge, ladder, methodLabel, h, openModal, confirmDialog, toast, kv, busy, timeAgo, statusLine, statusColor } from './ui.js';
import { locations, deviceById, replaceDevices, state, loadDevices } from './state.js';
import { createGroupPicker } from './groups.js';
import { openPairModal } from './pairing.js';
import { locationSelect, hasLocations, tagEditor, unk, fmtDate, field, simBadge } from './fm.js';
import { loadTags, loadLocations } from './state.js';

// INFO / EDIT for one fleet device. Room Name is the primary display name everywhere.
export function openDeviceModal(deviceId) {
  const d0 = deviceById(deviceId);
  if (!d0) return;
  let modal;

  const room = h('input', { type: 'text', maxLength: 80 });
  const picker = createGroupPicker({ selected: d0.group_ids || [] });
  const location_ = h('input', { type: 'text', maxLength: 40, list: 'atvfc-locations', placeholder: 'e.g. Main house' });
  const locSel = locationSelect({ value: d0.location_id });
  const tagEd = tagEditor((d0.tags || []).map((t) => t.id));
  const serial = h('input', { type: 'text', maxLength: 80, value: d0.serial || '', placeholder: 'UNKNOWN', 'aria-label': 'Serial number' });
  const mac = h('input', { type: 'text', maxLength: 40, value: d0.mac || '', placeholder: 'UNKNOWN', 'aria-label': 'MAC address' });
  const host = h('input', { type: 'text', maxLength: 120, value: d0.hostname || '', placeholder: 'UNKNOWN', 'aria-label': 'Hostname' });
  const installed = h('input', { type: 'date', value: (d0.install_date || '').slice(0, 10), 'aria-label': 'Installation date' });
  const locList = h('datalist', { id: 'atvfc-locations' }, locations().map((l) => h('option', { value: l })));
  const deck = h('input', { type: 'text', maxLength: 40, placeholder: 'e.g. Main Deck' });
  const notes = h('textarea', { maxLength: 1000 });
  const details = h('div', { class: 'kv-grid' });

  function fill(d) {
    room.value = d.room_name; picker.setIds(d.group_ids || []); location_.value = d.location || ''; deck.value = d.deck || ''; notes.value = d.notes || '';
    const droid = d.provider === 'ANDROID_TV';
    pairBtn.textContent = droid ? 'Pair device' : 'PAIR';
    details.replaceChildren(
      h('div', null, h('div', { class: 'kv-label', text: 'Platform' }), platformBadge(d.provider)),
      kv(droid ? 'Device Name' : 'Apple TV Name', d.name), kv('IP Address', d.ip, true), kv('Identifier', d.identifier, true),
      kv('Model', d.model || 'UNKNOWN'), kv('Serial number', d.serial || 'UNKNOWN', true), kv('MAC address', d.mac || 'UNKNOWN', true), kv('Hostname', d.hostname || 'UNKNOWN', true),
      kv('Location', d.location_path || 'UNKNOWN'), kv('Installed', fmtDate(d.install_date) || 'UNKNOWN'), kv('Commissioned', fmtDate(d.commission_date) || 'UNKNOWN'),
      kv(droid ? 'Android Version' : 'tvOS Version', d.tvos_version || 'UNKNOWN'), droid ? null : kv('Build', d.build, true),
      h('div', null, h('div', { class: 'kv-label', text: 'Connection' }),
        statusLine(statusColor(d.status), d.status === 'online' ? 'ONLINE' : d.status === 'offline' ? 'OFFLINE' : 'UNKNOWN')),
      h('div', null, h('div', { class: 'kv-label', text: droid ? 'Pairing' : 'Companion' }),
        d.pairing_label ? statusLine(d.pairing_state === 'PAIRED' ? 'green' : 'amber', d.pairing_label) : d.paired === true ? statusLine('green', 'PAIRED') : d.paired === false ? statusLine('amber', 'Not paired') : statusLine('grey', 'UNKNOWN')),
      h('div', null, h('div', { class: 'kv-label', text: 'Network State' }), ladder(d.net_state, d.provider)),
      kv('Found By', methodLabel(d.discovery_method)), kv('Last Controlled', d.last_connected ? timeAgo(d.last_connected) : 'never'),
      droid ? null : kv('Current App', d.current_app || 'Not reported'), kv('Last Seen', timeAgo(d.last_seen)),
      h('div', null, h('div', { class: 'kv-label', text: 'Protocols' }),
        h('div', { class: 'chips' }, droid ? [h('span', { class: 'badge ' + (d.paired ? 'green' : ''), text: 'Android TV Remote v2' + (d.paired ? ' ✓' : '') })] : (d.protocols || []).map((p) => h('span', { class: 'badge ' + (p.paired ? 'green' : ''), text: p.protocol + (p.paired ? ' ✓' : '') })))),
    );
  }

  async function save(btn) {
    if (!room.value.trim()) { toast('Room name is required', 'warn'); room.focus(); return; }
    await busy(btn, async () => {
      try {
        const body = { room_name: room.value.trim(), group_ids: picker.getIds(), deck: deck.value, notes: notes.value, tag_ids: tagEd.getIds(),
          serial: serial.value.trim(), mac: mac.value.trim(), hostname: host.value.trim(), install_date: installed.value || '' };
        if (hasLocations()) body.location_id = locSel.value ? Number(locSel.value) : null; else body.location = location_.value;
        const data = await api.patch(`/devices/${deviceId}`, body);
        loadTags().catch(() => {}); loadLocations().catch(() => {});
        replaceDevices(state.devices.map((d) => (d.id === deviceId ? data.device : d)));
        toast('Saved', 'ok');
        modal.close();
      } catch (e) { toast(e.message, 'error'); }
    });
  }

  async function refresh(btn) {
    await busy(btn, async () => {
      try {
        const data = await api.post(`/devices/${deviceId}/refresh`);
        replaceDevices(state.devices.map((d) => (d.id === deviceId ? data.device : d)));
        fill(data.device);
        toast('Info refreshed', 'ok');
      } catch (e) { toast(e.message, 'error'); }
    });
  }

  async function remove() {
    const d = deviceById(deviceId);
    const yes = await confirmDialog({ title: 'Remove from fleet', message: `Remove ${d.room_name} from the fleet? Its pairing stays stored on this computer, so adding it again needs no new pairing.`, confirmLabel: 'Remove', danger: true });
    if (!yes) return;
    try { await api.del(`/devices/${deviceId}`); await loadDevices(); toast('Removed', 'ok'); modal.close(); }
    catch (e) { toast(e.message, 'error'); }
  }

  const saveBtn = h('button', { class: 'btn primary', type: 'button', text: 'Save', onclick: (e) => save(e.currentTarget) });
  const refreshBtn = h('button', { class: 'btn', type: 'button', text: 'Refresh info', onclick: (e) => refresh(e.currentTarget) });
  const pairBtn = h('button', { class: 'btn warn', type: 'button', text: 'Pair', onclick: () => {
    const d = deviceById(deviceId);
    openPairModal({ name: d.room_name, ip: d.ip, provider: d.provider, onPaired: async () => { await loadDevices(); fill(deviceById(deviceId)); } });
  } });
  const removeBtn = h('button', { class: 'btn danger', type: 'button', text: 'Remove', onclick: remove, style: { marginRight: 'auto' } });

  modal = openModal({
    title: 'Device', name: d0.room_name, sub: d0.ip, wide: true,
    body: [
      details,
      h('h3', { class: 'section-title', text: 'Edit', style: { margin: '24px 0 12px', borderTop: '1px solid var(--line)', paddingTop: '18px' } }),
      h('div', { class: 'row' },
        h('div', { class: 'field' }, h('label', { text: 'Room Name' }), room),
        h('div', { class: 'field' }, h('label', { text: 'Location' }), hasLocations() ? locSel : location_, locList,
          hasLocations() ? h('div', { class: 'hint', text: 'Locations are managed on the Locations page.' }) : h('div', { class: 'hint', text: 'Type a path such as Deck 2 / Cabin 5 to create it, or add locations on the Locations page.' }))),
      h('div', { class: 'field' }, h('label', { text: 'Groups' }), picker.el),
      h('div', { class: 'field' }, h('label', { text: 'Tags' }), tagEd.el),
      h('div', { class: 'row' }, h('div', { class: 'field' }, h('label', { text: 'Serial number' }), serial), h('div', { class: 'field' }, h('label', { text: 'MAC address' }), mac)),
      h('div', { class: 'row' }, h('div', { class: 'field' }, h('label', { text: 'Hostname' }), host), h('div', { class: 'field' }, h('label', { text: 'Installation date' }), installed)),
      h('div', { class: 'row' }, h('div', { class: 'field' }, h('label', { text: 'Deck / Area' }), deck)),
      h('div', { class: 'field' }, h('label', { text: 'Notes' }), notes),
    ],
    footer: [removeBtn, pairBtn, refreshBtn, saveBtn],
  });
  fill(d0);
  const closeOrig = modal.close;
  modal.close = () => { picker.destroy(); closeOrig(); };
  return modal;
}
