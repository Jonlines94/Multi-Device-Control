import { api } from './api.js';
import { h, clear, openModal, toast } from './ui.js';
import { icon } from './icons.js';
import { state, setSelection, loadDevices, loadGroups } from './state.js';
import { runOperation, launchTask, commandTask, reconnectTask } from './operations.js';
import { healthTask } from './health.js';
import { locationSelect, hasLocations, tagEditor, askText } from './fm.js';
import { startCommissioning } from './commissioning.js';
import { loadLocations, loadTags } from './state.js';

// BULK ACTIONS on the devices ticked in the table. Each one opens the operation drawer, which shows
// per-device progress and results. The same dialogs serve saved quick actions.
const COMMANDS = [
  ['home', 'Home'], ['back', 'Back'], ['menu', 'Menu (Apple TV)'], ['play_pause', 'Play / pause'],
  ['power_on', 'Wake'], ['power_off', 'Sleep'],
];
export const commandLabel = (c) => (COMMANDS.find((x) => x[0] === c) || [c, c])[1];
export const COMMAND_OPTIONS = COMMANDS;

const plural = (n) => `${n} device${n === 1 ? '' : 's'}`;
const field = (label, control, note) => h('label', { class: 'mfield' }, h('span', { class: 'kv-label', text: label }), control, note ? h('span', { class: 'mnote', text: note }) : null);

export function appSelect(id = 'bulk-app') {
  return h('select', { id, 'aria-label': 'Application' }, state.favourites.map((f, i) => h('option', { value: String(i), text: f.name })));
}

function launchDialog(ids) {
  if (!state.favourites.length) { toast('No applications yet. Add some under Applications.', 'warn'); return; }
  const sel = appSelect();
  const apple = h('input', { type: 'text', class: 'mono', 'aria-label': 'Apple TV identifier', readOnly: true });
  const droid = h('input', { type: 'text', class: 'mono', 'aria-label': 'Google TV identifier', readOnly: true });
  const sync = () => { const f = state.favourites[Number(sel.value)]; apple.value = f.apple_id || f.bundle_id || ''; droid.value = f.android_id || 'Not mapped'; };
  sel.addEventListener('change', sync); sync();
  const m = openModal({ title: 'Launch application', name: plural(ids.length),
    body: [field('Application', sel, 'Each device launches its own platform’s version.'),
      h('details', { class: 'adv' }, h('summary', { text: 'Advanced: technical identifiers' }), field('Apple TV bundle ID', apple), field('Google TV package', droid))],
    footer: [h('button', { class: 'btn quiet', type: 'button', text: 'Cancel', onclick: () => m.close() }),
      h('button', { class: 'btn primary', type: 'button', text: 'Launch', onclick: () => { const app = state.favourites[Number(sel.value)]; m.close(); runOperation({ title: `Launch ${app.name}`, sub: plural(ids.length), ids, task: launchTask(app) }); } })] });
}

function commandDialog(ids) {
  const sel = h('select', { 'aria-label': 'Command' }, COMMANDS.map(([v, l]) => h('option', { value: v, text: l })));
  const m = openModal({ title: 'Send command', name: plural(ids.length),
    body: [field('Command', sel, 'Sent to every selected device. A device that cannot do it reports “Not supported”; the rest still run.')],
    footer: [h('button', { class: 'btn quiet', type: 'button', text: 'Cancel', onclick: () => m.close() }),
      h('button', { class: 'btn primary', type: 'button', text: 'Send', onclick: () => { const c = sel.value; m.close(); runOperation({ title: commandLabel(c), sub: plural(ids.length), ids, task: commandTask(c) }); } })] });
}

function groupDialog(ids) {
  if (!state.groups.length) { toast('Create a group first (Groups page)', 'warn'); return; }
  const sel = h('select', { 'aria-label': 'Group' }, state.groups.map((g) => h('option', { value: String(g.id), text: `${g.name} (${g.member_count})` })));
  const m = openModal({ title: 'Add to group', name: plural(ids.length),
    body: [field('Group', sel, 'Devices already in the group are left as they are.')],
    footer: [h('button', { class: 'btn quiet', type: 'button', text: 'Cancel', onclick: () => m.close() }),
      h('button', { class: 'btn primary', type: 'button', text: 'Add', onclick: () => {
        const gid = Number(sel.value); const g = state.groups.find((x) => x.id === gid); m.close();
        runOperation({ title: `Add to ${g.name}`, sub: plural(ids.length), ids,
          task: async (id) => { try { await api.post(`/groups/${gid}/devices`, { device_ids: [id] }); return { status: 'success', detail: '' }; } catch (e) { return { status: 'failed', detail: e.message }; } },
          onDone: async () => { try { await Promise.all([loadGroups(), loadDevices()]); } catch (e) { /* the next poll catches up */ } } });
      } })] });
}

async function bulkEdit(body, ids, done) {
  try {
    const r = await api.post('/devices/bulk-edit', { device_ids: ids, ...body });
    await Promise.all([loadDevices(), loadGroups(), loadLocations(), loadTags()]);
    toast(`${plural(r.updated)} updated${r.snapshot ? ' · snapshot taken first (Settings → Backup & recovery)' : ''}`, 'ok', r.snapshot ? 6000 : 3600);
    return true;
  } catch (e) { toast(e.message, 'error', 6000); return false; }
}

function locationDialog(ids) {
  const sel = locationSelect({ none: 'Unassigned' });
  if (!hasLocations()) { toast('Add locations first (Locations page)', 'warn'); return; }
  const m = openModal({ title: 'Set location', name: plural(ids.length), body: [field('Location', sel, 'Replaces each device’s current location.')],
    footer: [h('button', { class: 'btn quiet', type: 'button', text: 'Cancel', onclick: () => m.close() }),
      h('button', { class: 'btn primary', type: 'button', text: 'Apply', onclick: async () => { if (await bulkEdit({ location_id: sel.value ? Number(sel.value) : null }, ids)) m.close(); } })] });
}

function tagsDialog(ids) {
  const ed = tagEditor([]);
  let mode = 'add';
  const seg = h('div', { class: 'seg' }, [['add', 'Add tags'], ['remove', 'Remove tags']].map(([k, l]) => h('button', { class: 'seg-btn' + (mode === k ? ' on' : ''), type: 'button', text: l, onclick: (e) => { mode = k; seg.querySelectorAll('.seg-btn').forEach((b) => b.classList.toggle('on', b === e.currentTarget)); } })));
  const m = openModal({ title: 'Tags', name: plural(ids.length), body: [seg, ed.el],
    footer: [h('button', { class: 'btn quiet', type: 'button', text: 'Cancel', onclick: () => m.close() }),
      h('button', { class: 'btn primary', type: 'button', text: 'Apply', onclick: async () => {
        const t = ed.getIds(); if (!t.length) { toast('Choose at least one tag', 'warn'); return; }
        if (await bulkEdit(mode === 'add' ? { add_tag_ids: t } : { remove_tag_ids: t }, ids)) m.close();
      } })] });
}

function maintenanceDialog(ids) {
  let on_ = true;
  const reason = h('input', { type: 'text', maxLength: 200, placeholder: 'e.g. Cabin refit', 'aria-label': 'Reason' });
  const seg = h('div', { class: 'seg' }, [[true, 'Start maintenance'], [false, 'End maintenance']].map(([k, l]) => h('button', { class: 'seg-btn' + (on_ === k ? ' on' : ''), type: 'button', text: l, onclick: (e) => { on_ = k; seg.querySelectorAll('.seg-btn').forEach((b) => b.classList.toggle('on', b === e.currentTarget)); reason.disabled = !k; } })));
  const m = openModal({ title: 'Maintenance mode', name: plural(ids.length), body: [seg, field('Reason', reason, 'Devices in maintenance stay controllable but raise no offline alerts and are counted separately.')],
    footer: [h('button', { class: 'btn quiet', type: 'button', text: 'Cancel', onclick: () => m.close() }),
      h('button', { class: 'btn primary', type: 'button', text: 'Apply', onclick: async () => { if (await bulkEdit({ maintenance: { enabled: on_, reason: on_ ? reason.value.trim() : '' } }, ids)) m.close(); } })] });
}

// Bulk rename: the preview is mandatory. Nothing is renamed until the exact old -> new list has been shown.
function renameDialog(ids) {
  const ordered = [...ids].sort((a, b) => (state.devices.find((d) => d.id === a) || {}).room_name.localeCompare((state.devices.find((d) => d.id === b) || {}).room_name, undefined, { numeric: true }));
  const prefix = h('input', { type: 'text', maxLength: 60, placeholder: 'e.g. Cabin ', 'aria-label': 'Prefix' });
  const start = h('input', { type: 'number', min: 0, value: 1, 'aria-label': 'First number', style: { width: '80px' } });
  const pad = h('input', { type: 'number', min: 0, max: 6, value: 2, 'aria-label': 'Digits', style: { width: '60px' } });
  const suffix = h('input', { type: 'text', maxLength: 40, placeholder: 'optional', 'aria-label': 'Suffix' });
  const out = h('div'); let plan = null;
  const apply = h('button', { class: 'btn primary', type: 'button', text: 'Rename devices', disabled: true, onclick: async () => {
    try { const r = await api.post('/devices/bulk-rename', { ...body(), confirm: true }); await loadDevices(); toast(`${plural(r.renamed)} renamed`, 'ok'); m.close(); } catch (e) { toast(e.message, 'error', 6000); }
  } });
  const body = () => ({ device_ids: ordered, prefix: prefix.value, start: Number(start.value) || 0, pad: Number(pad.value) || 0, suffix: suffix.value });
  async function preview() {
    clear(out); apply.disabled = true; plan = null;
    try { plan = await api.post('/devices/bulk-rename/preview', body()); } catch (e) { out.append(h('div', { class: 'page-note bad', text: e.message })); return; }
    out.append(h('div', { class: 'tbl-wrap', style: { maxHeight: '220px', marginTop: '10px' } }, h('table', { class: 'grid' }, h('thead', null, h('tr', null, [h('th', { text: 'Current name' }), h('th', { text: 'New name' })])),
      h('tbody', null, plan.changes.map((c) => h('tr', null, h('td', { class: 'dim', text: c.old }), h('td', { text: c.new })))))),
    plan.problems.length ? h('div', { class: 'page-note bad', text: plan.problems.join('. ') }) : h('div', { class: 'snote', text: 'Review the list, then rename.' }));
    apply.disabled = !plan.can_apply;
  }
  [prefix, start, pad, suffix].forEach((i) => i.addEventListener('input', () => { apply.disabled = true; }));
  const m = openModal({ title: 'Rename devices', name: plural(ids.length), wide: true,
    body: [h('p', { class: 'dim', style: { margin: '0 0 6px' }, text: 'Names are generated as prefix + number + suffix, in the current name order.' }),
      h('div', { style: { display: 'flex', gap: '10px', flexWrap: 'wrap', alignItems: 'flex-end' } }, field('Prefix', prefix), field('First number', start), field('Digits', pad), field('Suffix', suffix)), out],
    footer: [h('button', { class: 'btn quiet', type: 'button', text: 'Cancel', onclick: () => m.close() }), h('button', { class: 'btn', type: 'button', text: 'Preview', onclick: preview }), apply] });
}

export const bulk = {
  launch: launchDialog, command: commandDialog, group: groupDialog, location: locationDialog, tags: tagsDialog, maintenance: maintenanceDialog, rename: renameDialog,
  commission: (ids) => startCommissioning(ids),
  reconnect: (ids) => runOperation({ title: 'Reconnect', sub: plural(ids.length), ids, task: reconnectTask() }),
  diagnostics: (ids) => runOperation({ title: 'Health check', sub: plural(ids.length), ids, task: healthTask() }),
};

// The contextual bar above the table. `visibleIds` are the rows currently shown (after filters).
export function bulkBar(visibleIds) {
  const ids = [...state.selection];
  const n = ids.length;
  const shown = new Set(visibleIds);
  const inView = ids.filter((i) => shown.has(i)).length;
  const btn = (label, ic, fn, title) => h('button', { class: 'btn small', type: 'button', title, onclick: () => fn(ids) }, icon(ic, 13), label);
  return h('div', { class: 'sel-bar', role: 'region', 'aria-label': 'Selected devices' },
    h('span', { class: 'sel-count' }, h('b', { text: String(n) }), n === 1 ? ' device selected' : ' devices selected'),
    visibleIds.length && inView < visibleIds.length ? h('button', { class: 'btn small quiet', type: 'button', text: `Select all visible (${visibleIds.length})`, onclick: () => setSelection([...new Set([...state.selection, ...visibleIds])]) }) : null,
    h('span', { class: 'sel-sep' }),
    btn('Launch application', 'play', bulk.launch), btn('Send command', 'control', bulk.command), btn('Add to group', 'groups', bulk.group),
    btn('Reconnect', 'refresh', bulk.reconnect), btn('Diagnostics', 'pulse', bulk.diagnostics, 'Run a health check on each selected device'),
    h('span', { class: 'sel-sep' }),
    btn('Location', 'locations', bulk.location), btn('Tags', 'edit', bulk.tags), btn('Maintenance', 'pulse', bulk.maintenance), btn('Rename', 'edit', bulk.rename), btn('Commission', 'commissioning', bulk.commission),
    h('span', { class: 'spacer' }), h('button', { class: 'btn small quiet', type: 'button', text: 'Clear', onclick: () => setSelection([]) }));
}
