import { api } from './api.js';
import { h, clear, toast, busy, openModal, confirmDialog, platformBadge } from './ui.js';
import { state, on, loadDevices, loadGroups, setSelection, membersOf } from './state.js';
import { icon } from './icons.js';
import { shell, cmdButton } from './shell.js';

// ---------------------------------------------------------------------------------------- //
// GROUP PICKER - used wherever the GUI asks "which groups?" (edit device, wizard, add selected).
// Never forces the person to leave the workflow: [ + CREATE NEW GROUP ] creates one on the spot
// and ticks it.
// ---------------------------------------------------------------------------------------- //
export function createGroupPicker({ selected = [], compact = false, onChange } = {}) {
  const chosen = new Set(selected);
  const list = h('div', { class: 'gp-list' });
  const addRow = h('div', { class: 'gp-add' });
  const el = h('div', { class: 'gp' + (compact ? ' compact' : '') }, list, addRow);

  function draw() {
    clear(list);
    if (!state.groups.length) list.append(h('span', { class: 'faint', text: 'No groups yet.' }));
    state.groups.forEach((g) => list.append(h('label', { class: 'gp-item' },
      h('span', { class: 'check' }, h('input', { type: 'checkbox', checked: chosen.has(g.id), 'aria-label': `Group ${g.name}`,
        onchange: (e) => { if (e.target.checked) chosen.add(g.id); else chosen.delete(g.id); if (onChange) onChange([...chosen]); } })),
      h('span', { text: g.name }))));
  }
  function drawAdd(open = false) {
    clear(addRow);
    if (!open) {
      addRow.append(h('button', { class: 'btn small quiet', type: 'button', text: '+ Create new group', onclick: () => drawAdd(true) }));
      return;
    }
    const input = h('input', { type: 'text', maxLength: 40, placeholder: 'New group name', 'aria-label': 'New group name' });
    const make = async (btn) => {
      const name = input.value.trim();
      if (!name) { input.focus(); return; }
      await busy(btn, async () => {
        try {
          const g = (await api.post('/groups', { name })).group;
          await loadGroups();
          chosen.add(g.id); draw(); drawAdd(false);
          if (onChange) onChange([...chosen]);
          toast(`Group “${g.name}” created`, 'ok');
        } catch (e) { toast(e.message, 'error', 5000); input.focus(); }
      });
    };
    const btn = h('button', { class: 'btn small primary', type: 'button', text: 'Create', onclick: (e) => make(e.currentTarget) });
    input.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); btn.click(); } if (e.key === 'Escape') { e.stopPropagation(); drawAdd(false); } });
    addRow.append(h('div', { class: 'inline-form' }, input, btn, h('button', { class: 'btn small quiet', type: 'button', text: 'Cancel', onclick: () => drawAdd(false) })));
    input.focus();
  }
  draw(); drawAdd(false);
  const off = on('groups', draw);
  return { el, getIds: () => [...chosen], setIds(ids) { chosen.clear(); ids.forEach((i) => chosen.add(i)); draw(); }, destroy: off };
}

// Group badges for a device (any number of them).
export function groupBadges(device) {
  const gs = device.groups || [];
  if (!gs.length) return h('span', { class: 'faint', text: 'No group' });
  return h('span', { class: 'chips' }, gs.map((g) => h('span', { class: 'badge group', text: g.name })));
}

// ---------------------------------------------------------------------------------------- //
// GROUPS page
// ---------------------------------------------------------------------------------------- //
function groupDialog(group) {
  return new Promise((resolve) => {
    let done = false;
    const finish = (v) => { if (!done) { done = true; resolve(v); } };
    const name = h('input', { type: 'text', maxLength: 40, value: group ? group.name : '', placeholder: 'e.g. Guest Cabins', 'aria-label': 'Group name' });
    const desc = h('input', { type: 'text', maxLength: 200, value: group ? group.description : '', placeholder: 'Optional', 'aria-label': 'Description' });
    const err = h('div', { class: 'page-note bad' });
    const save = h('button', { class: 'btn primary', type: 'button', text: group ? 'Save' : 'Create', onclick: (e) => busy(e.currentTarget, async () => {
      if (!name.value.trim()) { err.textContent = 'A group needs a name.'; name.focus(); return; }
      try {
        const body = { name: name.value.trim(), description: desc.value.trim() };
        const r = group ? await api.patch(`/groups/${group.id}`, body) : await api.post('/groups', body);
        await loadGroups(); finish(r.group); m.close();
      } catch (e2) { err.textContent = e2.message; }
    }) });
    const m = openModal({
      title: group ? 'Rename group' : 'Create group',
      body: [h('div', { class: 'field' }, h('label', { text: 'Group name' }), name),
        h('div', { class: 'field' }, h('label', { text: 'Description' }), desc), err],
      footer: [h('button', { class: 'btn quiet', type: 'button', text: 'Cancel', onclick: () => m.close() }), save],
      onClose: () => finish(null),
    });
    [name, desc].forEach((i) => i.addEventListener('keydown', (e) => { if (e.key === 'Enter') save.click(); }));
    name.focus();
  });
}


const dot = (d) => h('span', { class: `dot ${d.status === 'online' ? 'green' : d.status === 'offline' ? 'red' : 'grey'}` });

async function setMembership(gid, ids, add) {
  if (!ids.length) return;
  try {
    const r = await api.post(`/groups/${gid}/devices${add ? '' : '/remove'}`, { device_ids: ids });
    await loadDevices();
    toast(add ? `${r.added ?? ids.length} added` : `${ids.length} removed`, 'ok');
  } catch (err) { toast(err.message, 'error'); }
}

export const groupsPage = {
  id: 'groups', label: 'Groups',
  sel: null,
  dragId: null,
  render(root) {
    shell.setPage({ title: 'Groups', actions: [cmdButton({ label: 'New group', icon: 'plus', primary: true, onclick: () => this.create() })] });
    this.left = h('div', { class: 'gleft' });
    this.head = h('div', { class: 'ghead' });
    this.members = h('div', { class: 'gpane', dataset: { zone: 'members' } });
    this.others = h('div', { class: 'gpane', dataset: { zone: 'others' } });
    this.filter = h('input', { type: 'text', placeholder: 'Filter devices…', 'aria-label': 'Filter devices not in this group', oninput: () => this.drawRight() });
    this.right = h('div', { class: 'gright' }, this.head,
      h('h3', { class: 'gh', text: 'In this group' }), this.members,
      h('div', { class: 'toolbar', style: { marginTop: '22px', marginBottom: '2px' } }, h('h3', { class: 'gh', text: 'Not in this group', style: { margin: 0, padding: 0 } }), h('span', { class: 'spacer' }), this.filter), this.others);
    this.dropOn(this.members, (id) => { const g = this.group(); if (g && id !== null && !(g.device_ids || []).includes(id)) setMembership(g.id, [id], true); });
    this.dropOn(this.others, (id) => { const g = this.group(); if (g && id !== null && (g.device_ids || []).includes(id)) setMembership(g.id, [id], false); });
    root.append(h('div', { class: 'gsplit' }, this.left, this.right));
    this.draw();
    this.offs = [on('groups', () => this.draw()), on('devices', () => this.draw())];
    loadGroups().catch(() => {});
  },
  async create() { const g = await groupDialog(null); if (g) { this.sel = g.id; this.draw(); } },
  group() { return state.groups.find((g) => g.id === this.sel) || state.groups[0] || null; },
  draw() {
    if (this.dragId !== null) return;   // never rebuild under an active drag
    const g = this.group();
    this.sel = g ? g.id : null;
    shell.setMeta(`${state.groups.length} group${state.groups.length === 1 ? '' : 's'}`);
    this.drawLeft(); this.drawRight();
  },
  dropOn(el, handler) {
    el.addEventListener('dragover', (e) => { if (this.dragId === null) return; e.preventDefault(); e.dataTransfer.dropEffect = 'move'; el.classList.add('dragover'); });
    el.addEventListener('dragleave', (e) => { if (!el.contains(e.relatedTarget)) el.classList.remove('dragover'); });
    el.addEventListener('drop', (e) => { e.preventDefault(); el.classList.remove('dragover'); const id = this.dragId; this.dragId = null; handler(id); });
  },
  drawLeft() {
    clear(this.left);
    this.left.append(h('h3', { text: 'Groups' }));
    state.groups.forEach((g) => {
      const row = h('div', { class: 'glist-row' + (g.id === this.sel ? ' on' : ''), tabindex: 0, role: 'button', title: g.description || '',
        onclick: () => { this.sel = g.id; this.draw(); }, onkeydown: (e) => { if (e.key === 'Enter') row.click(); } },
        h('span', { text: g.name }), h('span', { class: 'n', text: String(g.member_count) }));
      this.dropOn(row, (id) => { if (id !== null && !(g.device_ids || []).includes(id)) setMembership(g.id, [id], true); });
      this.left.append(row);
    });
    this.left.append(h('button', { class: 'btn small', type: 'button', onclick: () => this.create() }, icon('plus', 13), 'New group'));
    if (state.groups.length) this.left.append(h('div', { class: 'faint', style: { padding: '10px 12px 0', fontSize: '11.5px' }, text: 'Drag a device onto a group to add it.' }));
  },
  deviceRow(d, g, inGroup) {
    const row = h('div', { class: 'drow', draggable: true, dataset: { id: d.id } },
      h('span', { class: 'grip' }, icon('grip', 14)), dot(d), h('span', { class: 'nm', text: d.room_name }), platformBadge(d.provider, true),
      h('span', { class: 'mono faint', text: d.ip }),
      h('button', { class: 'btn small quiet', type: 'button', title: inGroup ? 'Remove from this group only' : 'Add to this group',
        onclick: (e) => busy(e.currentTarget, () => setMembership(g.id, [d.id], !inGroup)) }, inGroup ? 'Remove' : 'Add'));
    row.addEventListener('dragstart', (e) => { this.dragId = d.id; row.classList.add('dragging'); e.dataTransfer.effectAllowed = 'move'; e.dataTransfer.setData('text/plain', String(d.id)); });
    row.addEventListener('dragend', () => { this.dragId = null; row.classList.remove('dragging'); this.draw(); });
    return row;
  },
  drawRight() {
    const g = this.group();
    clear(this.head); clear(this.members); clear(this.others);
    if (!g) {
      this.head.append(h('div', { class: 'empty', style: { width: '100%' } }, h('h3', { text: 'No groups yet' }),
        h('p', { text: 'Create groups such as Guest, Crew or Lower deck – for any property and any arrangement.' }),
        h('button', { class: 'btn primary', type: 'button', text: 'Create group', onclick: () => this.create() })));
      this.filter.parentElement.classList.add('hidden');
      return;
    }
    this.filter.parentElement.classList.remove('hidden');
    const mine = state.devices.filter((d) => (g.device_ids || []).includes(d.id));
    const rest = state.devices.filter((d) => !(g.device_ids || []).includes(d.id));
    const q = this.filter.value.trim().toLowerCase();
    this.head.append(
      h('div', { style: { flex: 1, minWidth: 0 } }, h('h2', { text: g.name }), h('div', { class: 'page-note', text: g.description || `${mine.length} device${mine.length === 1 ? '' : 's'}` })),
      h('button', { class: 'btn small', type: 'button', disabled: !mine.length, title: 'Select this group and open Control', onclick: () => { setSelection(membersOf(g.id), [g.id]); location.hash = '#/control'; } }, icon('control', 13), 'Control'),
      h('button', { class: 'btn small quiet', type: 'button', onclick: () => groupDialog(g) }, icon('edit', 13), 'Rename'),
      h('button', { class: 'btn small danger', type: 'button', onclick: async () => {
        const n = g.member_count;
        const yes = await confirmDialog({ title: 'Delete group', confirmLabel: 'Delete', danger: true,
          message: n ? `Delete the group ${g.name}? Its ${n} device${n === 1 ? '' : 's'} stay in the fleet and in any other groups.` : `Delete the empty group ${g.name}?` });
        if (!yes) return;
        try { await api.del(`/groups/${g.id}`); this.sel = null; await loadDevices(); toast('Group deleted', 'ok'); } catch (err) { toast(err.message, 'error'); }
      } }, icon('trash', 13), 'Delete'));
    if (!mine.length) this.members.append(h('div', { class: 'faint', style: { padding: '12px 6px' }, text: 'No devices in this group yet. Drag one here, or use Add below.' }));
    mine.forEach((d) => this.members.append(this.deviceRow(d, g, true)));
    const shown = rest.filter((d) => !q || d.room_name.toLowerCase().includes(q) || d.ip.includes(q));
    if (!shown.length) this.others.append(h('div', { class: 'faint', style: { padding: '12px 6px' }, text: rest.length ? 'No match.' : 'Every device is already in this group.' }));
    shown.forEach((d) => this.others.append(this.deviceRow(d, g, false)));
  },
  cleanup() { (this.offs || []).forEach((f) => f()); },
};
