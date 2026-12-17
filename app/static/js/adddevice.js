import { api } from './api.js';
import { h, openModal, toast, busy } from './ui.js';
import { loadDevices, loadStatus } from './state.js';
import { createGroupPicker } from './groups.js';
import { addDeviceChecked } from './fm.js';

// ADD DEVICE: add one device by IP address (the platform is detected, Apple TV first).
// Nothing is ever added automatically; Discovery is the way to find devices on the network.
export function openAddDevice({ onAdded, ip: presetIp = '' } = {}) {
  const ip = h('input', { type: 'text', value: presetIp, placeholder: '192.168.1.50', autocomplete: 'off', spellcheck: false, 'aria-label': 'IP address' });
  const room = h('input', { type: 'text', maxLength: 80, placeholder: 'Defaults to the device name', 'aria-label': 'Room name' });
  const picker = createGroupPicker({});
  const err = h('div', { class: 'page-note bad' });
  const go = h('button', { class: 'btn primary', type: 'button', text: 'Add device', onclick: (e) => busy(e.currentTarget, async () => {
    err.textContent = '';
    if (!ip.value.trim()) { err.textContent = 'Enter the device’s IP address.'; ip.focus(); return; }
    try {
      const r = await addDeviceChecked({ ip: ip.value.trim(), room_name: room.value.trim() || undefined, group_ids: picker.getIds(), sources: ['manual'] });
      if (!r) return;
      await Promise.allSettled([loadDevices(), loadStatus()]);
      toast(`${r.device.room_name} added`, 'ok');
      picker.destroy(); m.close();
      if (onAdded) onAdded(r.device);
    } catch (e) {
      err.textContent = e.message;
      const why = (e.data && e.data.why) || [];
      if (why.length) err.append(h('ul', { class: 'twhy' }, why.map((t) => h('li', { text: t }))));
    }
  }) });
  const m = openModal({
    title: 'Add device',
    body: [h('div', { class: 'field' }, h('label', { text: 'IP address' }), ip, h('div', { class: 'hint', text: 'The platform (Apple TV or Google TV) is detected from the device.' })),
      h('div', { class: 'field' }, h('label', { text: 'Room name' }), room),
      h('div', { class: 'field' }, h('label', { text: 'Groups' }), picker.el), err],
    footer: [h('button', { class: 'btn quiet', type: 'button', text: 'Cancel', onclick: () => { picker.destroy(); m.close(); } }), go],
  });
  [ip, room].forEach((i) => i.addEventListener('keydown', (e) => { if (e.key === 'Enter') go.click(); }));
  ip.focus();
}
