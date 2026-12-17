import { api } from './api.js';
import { h, clear, openModal, confirmDialog, toast } from './ui.js';
import { icon } from './icons.js';
import { state, membersOf, groupById } from './state.js';
import { runOperation, launchTask, commandTask } from './operations.js';
import { COMMAND_OPTIONS, commandLabel, appSelect } from './bulk.js';

// SAVED FLEET ACTIONS ("quick actions"): a name, a target (all devices or a group) and one action.
// Examples: Guest Netflix = Guest group -> Launch Netflix;  All Home = All devices -> Home.
// They are stored on the server and run through the operation drawer. No scheduling.
export const quick = { list: [], loaded: false };

export async function loadQuickActions() {
  try { quick.list = (await api.get('/fleet-actions')).actions; quick.loaded = true; } catch (e) { /* keep what we have */ }
}

const appFor = (key) => state.favourites.find((f) => f.bundle_id === key);

export function describe(a) {
  const who = a.target_type === 'all' ? 'All devices'
    : a.target_type === 'group' ? a.target_ids.map((i) => (groupById(i) || { name: 'Deleted group' }).name).join(' + ')
      : `${a.target_ids.length} devices`;
  const what = a.action === 'launch_app' ? `Launch ${(appFor(a.params.app) || { name: 'unknown app' }).name}` : commandLabel(a.params.command);
  return `${who} → ${what}`;
}

export function targetIds(a) {
  const ids = a.target_type === 'all' ? state.devices.map((d) => d.id)
    : a.target_type === 'group' ? a.target_ids.flatMap((g) => membersOf(g)) : a.target_ids;
  const live = new Set(state.devices.map((d) => d.id));
  return [...new Set(ids)].filter((i) => live.has(i));
}

export function runQuickAction(a) {
  const ids = targetIds(a);
  if (!ids.length) { toast(`${a.name}: there are no devices in this target`, 'warn'); return; }
  let task;
  if (a.action === 'launch_app') {
    const app = appFor(a.params.app);
    if (!app) { toast(`${a.name}: the application is no longer in the list`, 'error'); return; }
    task = launchTask(app);
  } else task = commandTask(a.params.command);
  runOperation({ title: a.name, sub: `${describe(a)} · ${ids.length} device${ids.length === 1 ? '' : 's'}`, ids, task });
}

function editor(existing, onSaved) {
  const name = h('input', { type: 'text', maxLength: 60, value: existing ? existing.name : '', placeholder: 'e.g. Guest Netflix', 'aria-label': 'Name' });
  const target = h('select', { 'aria-label': 'Target' }, h('option', { value: 'all', text: 'All devices' }), state.groups.length ? h('option', { value: 'group', text: 'A group' }) : null);
  const group = h('select', { 'aria-label': 'Group' }, state.groups.map((g) => h('option', { value: String(g.id), text: `${g.name} (${g.member_count})` })));
  const action = h('select', { 'aria-label': 'Action' }, h('option', { value: 'launch_app', text: 'Launch application' }), h('option', { value: 'command', text: 'Send command' }));
  const app = appSelect('qa-app');
  const cmd = h('select', { 'aria-label': 'Command' }, COMMAND_OPTIONS.map(([v, l]) => h('option', { value: v, text: l })));
  const row = (label, ...c) => h('div', { class: 'mfield' }, h('span', { class: 'kv-label', text: label }), ...c);
  const rGroup = row('Group', group), rApp = row('Application', app), rCmd = row('Command', cmd);
  function show() { rGroup.hidden = target.value !== 'group'; rApp.hidden = action.value !== 'launch_app'; rCmd.hidden = action.value !== 'command'; }
  if (existing) {
    target.value = existing.target_type === 'group' ? 'group' : 'all';
    if (existing.target_type === 'group' && existing.target_ids[0]) group.value = String(existing.target_ids[0]);
    action.value = existing.action;
    if (existing.action === 'launch_app') { const i = state.favourites.findIndex((f) => f.bundle_id === existing.params.app); if (i >= 0) app.value = String(i); } else cmd.value = existing.params.command;
  }
  [target, action].forEach((e) => e.addEventListener('change', show)); show();
  const m = openModal({ title: existing ? 'Edit quick action' : 'New quick action',
    body: [row('Name', name), row('Target', target), rGroup, row('Action', action), rApp, rCmd],
    footer: [h('button', { class: 'btn quiet', type: 'button', text: 'Cancel', onclick: () => m.close() }),
      h('button', { class: 'btn primary', type: 'button', text: 'Save', onclick: async () => {
        const body = { name: name.value.trim(), target_type: target.value, target_ids: target.value === 'group' ? [Number(group.value)] : [], action: action.value,
          params: action.value === 'launch_app' ? { app: (state.favourites[Number(app.value)] || {}).bundle_id } : { command: cmd.value } };
        if (!body.name) { toast('Give the quick action a name', 'warn'); return; }
        try { if (existing) await api.put(`/fleet-actions/${existing.id}`, body); else await api.post('/fleet-actions', body); m.close(); await onSaved(); toast('Quick action saved', 'ok'); }
        catch (e) { toast(e.message, 'error', 5000); }
      } })] });
  setTimeout(() => name.focus(), 30);
}

// The Overview section.
export function quickActionsSection() {
  const body = h('div', { class: 'qa-list' });
  const el = h('div', { class: 'panel qa' },
    h('div', { class: 'toolbar', style: { marginBottom: '6px' } }, h('h3', { class: 'section-title', text: 'Quick actions', style: { margin: 0 } }), h('span', { class: 'spacer' }),
      h('button', { class: 'btn small', type: 'button', onclick: () => editor(null, reload) }, icon('plus', 13), 'New quick action')), body);
  function draw() {
    clear(body);
    if (!quick.list.length) { body.append(h('div', { class: 'faint', style: { padding: '6px 0' }, text: 'Save a target and an action you repeat, such as Guest group → Launch Netflix, and run it from here with one click.' })); return; }
    quick.list.forEach((a) => body.append(h('div', { class: 'qa-row' },
      h('div', { class: 'qa-text' }, h('span', { class: 'qa-name', text: a.name }), h('span', { class: 'qa-desc', text: describe(a) })),
      h('button', { class: 'btn small primary', type: 'button', onclick: () => runQuickAction(a) }, icon('play', 12), 'Run'),
      h('button', { class: 'btn small quiet icon', type: 'button', title: 'Edit', 'aria-label': `Edit ${a.name}`, onclick: () => editor(a, reload) }, icon('edit', 13)),
      h('button', { class: 'btn small quiet icon', type: 'button', title: 'Delete', 'aria-label': `Delete ${a.name}`, onclick: async () => {
        if (!(await confirmDialog({ title: 'Delete quick action', message: `Delete “${a.name}”? Devices and groups are not affected.`, confirmLabel: 'Delete', danger: true }))) return;
        try { await api.del(`/fleet-actions/${a.id}`); await reload(); } catch (e) { toast(e.message, 'error'); }
      } }, icon('trash', 13)))));
  }
  async function reload() { await loadQuickActions(); draw(); }
  draw(); reload();
  return { el, draw };
}
