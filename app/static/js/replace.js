import { api } from './api.js';
import { h, clear, toast, openModal, busy } from './ui.js';
import { state, loadDevices, loadLocations, loadTags } from './state.js';
import { field, plural } from './fm.js';

// REPLACE DEVICE: a new unit takes over the old unit's place in the installation. The preview lists exactly
// what moves (name, location, groups, tags, notes, application settings, saved actions) and what never does
// (credentials, identifiers, MAC, serial, IP address, provider authentication state). The new device must be
// paired and provisioned on its own: applications show RE-PROVISION REQUIRED until that is done.
export function openReplace(oldId) {
  const old = state.devices.find((d) => d.id === oldId);
  if (!old) return;
  const candidates = state.devices.filter((d) => d.id !== oldId && !d.replacement_of_device_id);
  if (!candidates.length) { toast('Add or discover the new device first, then replace the old one with it.', 'warn', 5000); return; }
  const sel = h('select', { 'aria-label': 'New device' }, h('option', { value: '', text: 'Choose the new device…' }),
    candidates.sort((a, b) => a.room_name.localeCompare(b.room_name, undefined, { numeric: true })).map((d) => h('option', { value: String(d.id), text: `${d.room_name} · ${d.ip}` })));
  const view = h('div');
  const err = h('div', { class: 'page-note bad' });
  let pv = null;
  const confirmBtn = h('button', { class: 'btn primary', type: 'button', text: 'Replace device', disabled: true, onclick: (e) => busy(e.currentTarget, async () => {
    try {
      const r = await api.post('/replace', { old_id: oldId, new_id: pv.new.id, confirm: true });
      await Promise.all([loadDevices(), loadLocations(), loadTags()]);
      m.close(); toast(`${r.new_name || pv.new.name} now replaces ${old.room_name}`, 'ok', 5000);
    } catch (er) { err.textContent = er.message; }
  }) });
  const list = (label, items, empty) => h('div', { class: 'kvrow', style: { height: 'auto', padding: '6px 0', alignItems: 'flex-start' } }, h('span', { text: label }),
    h('b', { style: { fontWeight: 400, textAlign: 'right', maxWidth: '60%' }, text: items && items.length ? items.join(', ') : empty }));
  async function preview() {
    err.textContent = ''; pv = null; confirmBtn.disabled = true; clear(view);
    if (!sel.value) return;
    try { pv = await api.post('/replace/preview', { old_id: oldId, new_id: Number(sel.value) }); } catch (e) { err.textContent = e.message; return; }
    const t = pv.transfer;
    view.append(h('h3', { class: 'section-title', text: 'What moves to the new device', style: { marginTop: '14px' } }),
      h('div', { class: 'kvrow' }, h('span', { text: 'Friendly name' }), h('b', { style: { fontWeight: 400 }, text: `${t.friendly_name.from} → ${t.friendly_name.to}` })),
      list('Location', [t.location], '(none)'), list('Groups', t.groups, 'None'), list('Tags', t.tags, 'None'),
      h('div', { class: 'kvrow' }, h('span', { text: 'Notes' }), h('b', { style: { fontWeight: 400 }, text: t.notes ? 'Moved' : 'None' })),
      list('Application settings', t.applications, 'None'), list('Saved actions pointing at the old device', t.saved_actions, 'None'),
      h('h3', { class: 'section-title', text: 'What never moves', style: { marginTop: '14px' } }),
      h('ul', { class: 'dim', style: { margin: '4px 0', paddingLeft: '18px', fontSize: '12.5px' } }, pv.not_transferred.map((x) => h('li', { text: x }))),
      h('h3', { class: 'section-title', text: 'After the replacement', style: { marginTop: '14px' } }),
      h('div', { class: 'kvrow' }, h('span', { text: 'Old device' }), h('b', { style: { fontWeight: 400 }, text: `${pv.after.old_name} · Replaced (history kept)` })),
      h('div', { class: 'kvrow' }, h('span', { text: 'Application provisioning' }), h('b', { style: { fontWeight: 400 }, text: pv.after.provisioning === '-' ? 'Nothing to re-provision' : 'RE-PROVISION REQUIRED' })),
      pv.after.new_must_be_paired_independently ? h('div', { class: 'snote', text: 'The new device is not paired yet. Pair it after the replacement.' }) : null,
      pv.cross_platform ? h('div', { class: 'banner warn', style: { marginTop: '8px' } }, 'The two devices use different platforms. Application settings may not map across.') : null,
      (pv.problems || []).length ? h('div', { class: 'page-note bad', text: pv.problems.join('. ') }) : null);
    confirmBtn.disabled = !pv.can_apply;
  }
  sel.addEventListener('change', preview);
  const m = openModal({ title: 'Replace device', name: old.room_name, sub: old.ip, wide: true,
    body: [h('p', { class: 'dim', text: 'Choose the unit that is taking its place. Nothing changes until you confirm.', style: { margin: '0 0 6px' } }), field('New device', sel), view, err],
    footer: [h('button', { class: 'btn quiet', type: 'button', text: 'Cancel', onclick: () => m.close() }), confirmBtn] });
}
