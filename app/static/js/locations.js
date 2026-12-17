import { api } from './api.js';
import { h, clear, toast, openModal, confirmDialog } from './ui.js';
import { icon } from './icons.js';
import { state, on, loadLocations, loadDevices, flatLocations } from './state.js';
import { shell, cmdButton } from './shell.js';
import { field, plural, askText, stateWord } from './fm.js';

// LOCATIONS: a generic hierarchy under the installation. Types are labels only (Area, Floor, Deck, Zone, Room,
// Custom); the product has no built-in site vocabulary. Deleting a location that holds devices always needs a
// decision: move them to another location (or leave them unassigned) and confirm.
let selected = null;   // location id being inspected

const TYPE_LABEL = (t) => stateWord(t);

function typeSelect(types, value) {
  const s = h('select', { 'aria-label': 'Type' }, types.map((t) => h('option', { value: t, text: TYPE_LABEL(t) })));
  s.value = value || types[0];
  return s;
}
function parentSelect(excludeId, value) {
  const bad = new Set();
  if (excludeId) { // a location cannot move under itself or its own descendants
    const locs = flatLocations();
    const idx = locs.findIndex((l) => l.id === excludeId);
    if (idx >= 0) { bad.add(excludeId); for (let i = idx + 1; i < locs.length && locs[i].depth > locs[idx].depth; i++) bad.add(locs[i].id); }
  }
  const s = h('select', { 'aria-label': 'Inside' }, h('option', { value: '', text: 'Top level' }),
    flatLocations().filter((l) => !bad.has(l.id)).map((l) => h('option', { value: String(l.id), text: `${' '.repeat(l.depth)}${l.name}` })));
  s.value = value ? String(value) : '';
  return s;
}

function editDialog(types, loc, defaults = {}) {
  const name = h('input', { type: 'text', maxLength: 80, value: loc ? loc.name : '', 'aria-label': 'Name' });
  const type = typeSelect(types, loc ? loc.type : defaults.type || 'AREA');
  const parent = parentSelect(loc && loc.id, loc ? loc.parent_id : defaults.parent_id);
  const notes = h('input', { type: 'text', maxLength: 500, value: loc ? loc.notes || '' : '', 'aria-label': 'Notes' });
  const err = h('div', { class: 'page-note bad' });
  const m = openModal({ title: loc ? 'Edit location' : 'Add location',
    body: [field('Name', name), field('Type', type, 'A label only. Use whatever fits the installation.'), field('Inside', parent), field('Notes', notes), err],
    footer: [h('button', { class: 'btn quiet', type: 'button', text: 'Cancel', onclick: () => m.close() }),
      h('button', { class: 'btn primary', type: 'button', text: loc ? 'Save' : 'Add location', onclick: async () => {
        err.textContent = '';
        if (!name.value.trim()) { err.textContent = 'Enter a name.'; name.focus(); return; }
        const body = { name: name.value.trim(), type: type.value, notes: notes.value.trim(), parent_id: parent.value ? Number(parent.value) : null };
        try {
          if (loc) await api.patch(`/locations/${loc.id}`, body); else await api.post('/locations', body);
          await Promise.all([loadLocations(), loadDevices()]); m.close(); toast(loc ? 'Location saved' : 'Location added', 'ok');
        } catch (e) { err.textContent = e.message; }
      } })] });
  setTimeout(() => name.focus(), 30);
}

async function deleteDialog(loc) {
  const kids = (loc.children || []).length;
  if (kids) { toast(`${loc.name} has ${plural(kids, 'sub-location')}. Move or delete those first.`, 'warn', 5000); return; }
  if (!loc.device_count) {
    if (await confirmDialog({ title: 'Delete location', message: `Delete “${loc.path}”? No devices are assigned to it.`, confirmLabel: 'Delete', danger: true })) {
      try { await api.del(`/locations/${loc.id}`); await loadLocations(); toast('Location deleted', 'ok'); } catch (e) { toast(e.message, 'error'); }
    }
    return;
  }
  const others = flatLocations().filter((l) => l.id !== loc.id);
  const target = h('select', { 'aria-label': 'Move devices to' }, h('option', { value: '0', text: 'Leave unassigned' }), others.map((l) => h('option', { value: String(l.id), text: `${' '.repeat(l.depth)}${l.name}` })));
  const ok = h('input', { type: 'checkbox', 'aria-label': 'Confirm' });
  const go = h('button', { class: 'btn danger', type: 'button', text: 'Delete location', disabled: true, onclick: async () => {
    try { const r = await api.del(`/locations/${loc.id}?reassign_to=${target.value}&confirm=true`); await Promise.all([loadLocations(), loadDevices()]); m.close(); toast(`Location deleted · ${plural(r.devices_moved)} moved`, 'ok'); } catch (e) { toast(e.message, 'error', 5000); }
  } });
  ok.addEventListener('change', () => { go.disabled = !ok.checked; });
  const m = openModal({ title: 'Delete location', name: loc.path,
    body: [h('p', { text: `${plural(loc.device_count)} ${loc.device_count === 1 ? 'is' : 'are'} assigned here. Choose where they go before this location is deleted.`, style: { margin: '0 0 6px' } }),
      field('Move devices to', target),
      h('label', { class: 'check', style: { marginTop: '12px', gap: '8px' } }, ok, `I understand ${loc.device_count === 1 ? 'this device' : 'these devices'} will be moved`)],
    footer: [h('button', { class: 'btn quiet', type: 'button', text: 'Cancel', onclick: () => m.close() }), go] });
}

// Assign devices to a location: a checklist of fleet devices.
function assignDialog(loc) {
  const rows = [...state.devices].sort((a, b) => a.room_name.localeCompare(b.room_name, undefined, { numeric: true }));
  const picked = new Set(rows.filter((d) => d.location_id === loc.id).map((d) => d.id));
  const start = new Set(picked);
  const q = h('input', { type: 'text', placeholder: 'Filter devices', 'aria-label': 'Filter devices' });
  const list = h('div', { class: 'tbl-wrap', style: { maxHeight: '300px', marginTop: '8px' } });
  const count = h('span', { class: 'faint' });
  function draw() {
    clear(list);
    const t = q.value.trim().toLowerCase();
    rows.filter((d) => !t || d.room_name.toLowerCase().includes(t) || (d.ip || '').includes(t)).forEach((d) => list.append(
      h('label', { class: 'kvrow', style: { cursor: 'pointer', padding: '0 6px' } },
        h('span', null, h('input', { type: 'checkbox', checked: picked.has(d.id), onchange: (e) => { if (e.target.checked) picked.add(d.id); else picked.delete(d.id); count.textContent = `${picked.size} selected`; } }), ` ${d.room_name}`),
        h('span', { class: 'faint', text: d.location_path && d.location_id !== loc.id ? d.location_path : '' }))));
    count.textContent = `${picked.size} selected`;
  }
  q.addEventListener('input', draw);
  const m = openModal({ title: 'Assign devices', name: loc.path, body: [q, list, count],
    footer: [h('button', { class: 'btn quiet', type: 'button', text: 'Cancel', onclick: () => m.close() }),
      h('button', { class: 'btn primary', type: 'button', text: 'Save assignment', onclick: async () => {
        const add = [...picked].filter((i) => !start.has(i)), remove = [...start].filter((i) => !picked.has(i));
        try {
          if (add.length) await api.post('/locations/assign', { device_ids: add, location_id: loc.id });
          if (remove.length) await api.post('/locations/assign', { device_ids: remove, location_id: null });
          await Promise.all([loadLocations(), loadDevices()]); m.close(); toast(`${add.length} assigned · ${remove.length} unassigned`, 'ok');
        } catch (e) { toast(e.message, 'error'); }
      } })] });
  draw();
}

export const locationsPage = {
  id: 'locations', label: 'Locations',
  async render(root) {
    shell.setPage({ title: 'Locations', actions: [cmdButton({ label: 'Add location', icon: 'plus', primary: true, onclick: () => editDialog(state.locations.types, null, { parent_id: selected }) })] });
    this.tree = h('div'); this.side = h('div');
    root.append(h('div', { class: 'cols2', style: { gridTemplateColumns: 'minmax(0, 1.3fr) minmax(0, 1fr)' } }, this.tree, this.side));
    this.offs = [on('locations', () => this.draw()), on('devices', () => this.draw())];
    try { await loadLocations(); } catch (e) { this.tree.append(h('div', { class: 'faint', text: e.message })); }
  },
  draw() {
    const L = state.locations; if (!L) return;
    const all = flatLocations();
    shell.setMeta(`${plural(all.length, 'location')}${L.unassigned ? ` · ${L.unassigned} unassigned` : ''}`);
    clear(this.tree);
    const find = (nodes, id) => { for (const n of nodes) { if (n.id === id) return n; const r = find(n.children || [], id); if (r) return r; } return null; };
    L.sites.forEach((site) => {
      const renameSite = async () => { const n = await askText({ title: 'Rename installation', label: 'Installation name', value: site.name }); if (n) { try { await api.put(`/sites/${site.id}`, { name: n }); await loadLocations(); } catch (e) { toast(e.message, 'error'); } } };
      this.tree.append(h('div', { class: 'lrow', style: { fontWeight: 600 } }, h('span', { class: 'lname', text: site.name }), h('span', { class: 'lcount', text: String(site.total_devices) }),
        h('span', { class: 'lact', style: { opacity: 1 } }, h('button', { class: 'btn tiny quiet', type: 'button', text: 'Rename', onclick: renameSite }))));
      const build = (nodes) => h('ul', { class: 'ltree' }, nodes.map((n) => h('li', null,
        h('div', { class: 'lrow' + (selected === n.id ? ' sel' : ''), tabindex: 0, onclick: () => { selected = n.id; this.draw(); }, onkeydown: (e) => { if (e.key === 'Enter') { selected = n.id; this.draw(); } } },
          h('span', { class: 'lname', text: n.name, title: n.path }), h('span', { class: 'ltype', text: TYPE_LABEL(n.type) }),
          h('span', { class: 'lcount', title: 'Devices here (including sub-locations)', text: String(n.total_devices) })),
        (n.children || []).length ? build(n.children) : null)));
      if (site.children.length) this.tree.append(build(site.children));
      else this.tree.append(h('div', { class: 'empty', style: { marginTop: '12px' } }, h('h3', { text: 'No locations yet' }),
        h('p', { text: 'Add the areas, floors, zones or rooms that make sense for this installation. Devices can then be placed in them.' }),
        h('button', { class: 'btn primary', type: 'button', text: 'Add location', onclick: () => editDialog(L.types, null) })));
    });
    if (L.unassigned) this.tree.append(h('div', { class: 'lrow', style: { marginTop: '8px', color: 'var(--dim)' } }, h('span', { class: 'lname', text: 'Unassigned devices' }), h('span', { class: 'lcount', text: String(L.unassigned) })));
    clear(this.side);
    const loc = selected ? find(L.sites.flatMap((s) => s.children), selected) : null;
    if (!loc) { this.side.append(h('div', { class: 'faint', text: all.length ? 'Select a location to see its devices.' : '' })); return; }
    const here = state.devices.filter((d) => d.location_id === loc.id);
    this.side.append(
      h('h3', { class: 'section-title', text: loc.path }),
      h('div', { class: 'toolbar' },
        h('button', { class: 'btn small', type: 'button', onclick: () => editDialog(L.types, null, { parent_id: loc.id }) }, icon('plus', 12), 'Add inside'),
        h('button', { class: 'btn small', type: 'button', text: 'Assign devices', onclick: () => assignDialog(loc) }),
        h('button', { class: 'btn small', type: 'button', onclick: () => editDialog(L.types, loc) }, icon('edit', 12), 'Edit'),
        h('button', { class: 'btn small danger', type: 'button', text: 'Delete', onclick: () => deleteDialog(loc) })),
      loc.notes ? h('div', { class: 'dim', text: loc.notes, style: { marginBottom: '8px' } }) : null,
      here.length ? h('div', null, here.map((d) => h('div', { class: 'kvrow' }, h('span', { text: d.room_name }), h('span', { class: 'faint', text: d.ip })))) : h('div', { class: 'faint', text: 'No devices are assigned directly to this location.' }));
  },
  cleanup() { (this.offs || []).forEach((f) => f()); },
};
