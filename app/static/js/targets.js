import { h, clear, statusColor, platformBadge } from './ui.js';
import { state, on, setSelection, toggleSelection, toggleGroup, groupSelected, selectAllDevices, selectionLabel } from './state.js';

// Shared "choose devices" panel used by Control, Applications and Netflix.
// It edits the same selection the Fleet page uses.
export function createTargets({ title = 'Devices' } = {}) {
  const list = h('div', { class: 'target-list' });
  const count = h('span', { class: 'sel-count' });
  const groupBox = h('div', { class: 'sel-groups' });
  const label = h('div', { class: 'sel-label' });
  // SELECT BY GROUP: tick several groups -> the union of their devices, each once.
  function drawGroups() {
    clear(groupBox);
    label.textContent = state.selection.size ? selectionLabel() : '';
    if (!state.groups.length) { groupBox.append(h('span', { class: 'faint', text: 'No groups yet. ' }), h('a', { href: '#/groups', text: 'Create groups' })); return; }
    groupBox.append(h('span', { class: 'sel-groups-title', text: 'Groups' }));
    state.groups.forEach((g) => groupBox.append(h('label', { class: 'gp-item' + (g.member_count ? '' : ' dim'), title: g.member_count ? `Select the ${g.member_count} devices in ${g.name}` : 'This group is empty' },
      h('span', { class: 'check' }, h('input', { type: 'checkbox', checked: groupSelected(g.id), disabled: !g.member_count, 'aria-label': `Select group ${g.name}`, onchange: (e) => toggleGroup(g.id, e.target.checked) })),
      h('span', { text: g.name }), h('span', { class: 'faint', text: ` ${g.member_count}` }))));
  }

  function update() {
    count.replaceChildren(h('b', { text: String(state.selection.size) }), ' selected');
    drawGroups();
    clear(list);
    if (!state.devices.length) {
      list.append(h('div', { class: 'faint', style: { padding: '14px 4px' } }, 'No devices in the fleet yet. ', h('a', { href: '#/discovery', text: 'Find devices' })));
      return;
    }
    state.devices.forEach((d) => {
      const on_ = state.selection.has(d.id);
      list.append(h('label', { class: 'target' },
        h('span', { class: 'check' }, h('input', { type: 'checkbox', checked: on_, 'aria-label': `Select ${d.room_name}`, onchange: (e) => toggleSelection(d.id, e.target.checked) })),
        h('span', { class: `dot ${statusColor(d.status)}` }),
        h('span', { class: 'tname', text: d.room_name, title: (d.groups || []).map((g) => g.name).join(', ') }), platformBadge(d.provider, true),
        h('span', { class: 'tip', text: d.ip })));
    });
  }

  const el = h('div', { class: 'panel' },
    h('h3', { class: 'section-title', text: title }),
    h('div', { class: 'toolbar', style: { marginBottom: '8px' } },
      h('button', { class: 'btn small', type: 'button', text: 'All', onclick: selectAllDevices }),
      h('button', { class: 'btn small quiet', type: 'button', text: 'Clear', onclick: () => setSelection([]) }), count),
    groupBox, label, list);
  update();
  const offs = [on('devices', update), on('selection', update), on('groups', update)];
  return { el, update, destroy: () => offs.forEach((f) => f()) };
}
