import { h, clear, openModal, toast } from './ui.js';
import { api } from './api.js';
import { state, on } from './state.js';
import { tileStatus, statusDot } from './wallcommon.js';

// DEVICE SELECTOR: pick the managed device for one slot. Selection saves immediately (no Save / Apply).
// A device already on THIS wall is shown but not selectable: ALREADY ON THIS WALL - SLOT n, with a jump to it.
export function openDeviceSelector({ wall, position, title, onDone, onJump, lockGroup = null }) {
  const onWall = new Map(wall.slot_list.filter((s) => s.device_id != null).map((s) => [s.device_id, s.position]));
  const here = wall.slot_list[position - 1];
  let q = '', platform = '', group = lockGroup ? String(lockGroup) : '', location = '', onlineOnly = false;
  const list = h('div', { class: 'wsel-list', role: 'listbox' });
  const count = h('span', { class: 'wsel-count' });
  const search = h('input', { type: 'text', placeholder: 'Search by name', 'aria-label': 'Search devices by name', autocomplete: 'off', spellcheck: false, oninput: (e) => { q = e.target.value.trim().toLowerCase(); draw(); } });
  const seg = h('div', { class: 'seg', role: 'group', 'aria-label': 'Platform' });
  const segs = [['', 'All'], ['APPLE_TV', 'Apple TV'], ['ANDROID_TV', 'Google TV']];
  const redrawSeg = () => { clear(seg); segs.forEach(([v, l]) => seg.append(h('button', { class: 'seg-btn' + (platform === v ? ' on' : ''), type: 'button', text: l, onclick: () => { platform = v; redrawSeg(); draw(); } }))); };
  // a GROUP WALL (0.21.0) only takes its own group's devices: the group filter is fixed
  const groupSel = h('select', { 'aria-label': 'Group', disabled: !!lockGroup, title: lockGroup ? 'This wall shows one group only (change it in Screens and group)' : '', onchange: (e) => { group = e.target.value; draw(); } }, h('option', { value: '', text: 'Any group' }),
    ...state.groups.map((g) => h('option', { value: String(g.id), text: g.name, selected: String(g.id) === group })));
  const locs = [...new Set(state.devices.map((d) => d.location_path).filter(Boolean))].sort((a, b) => a.localeCompare(b, undefined, { numeric: true }));
  const locSel = h('select', { 'aria-label': 'Location', onchange: (e) => { location = e.target.value; draw(); } }, h('option', { value: '', text: 'Any location' }),
    ...locs.map((l) => h('option', { value: l, text: l })));
  const onl = h('input', { type: 'checkbox', onchange: (e) => { onlineOnly = e.target.checked; draw(); } });

  async function pick(d) {
    try {
      const r = await api.put(`/screen-walls/${wall.id}/slots/${position}`, { device_id: d.id });
      m.close();
      onDone(r.wall);
    } catch (e) {
      if (e.code === 'DUPLICATE' && e.data && e.data.position) { toast(e.message, 'warn'); } else toast(e.message, 'error');
    }
  }
  function draw() {
    clear(list);
    const rows = state.devices.filter((d) => (d.lifecycle || 'ACTIVE') === 'ACTIVE')
      .filter((d) => !q || d.room_name.toLowerCase().includes(q))
      .filter((d) => !platform || d.provider === platform)
      .filter((d) => !group || (d.group_ids || []).includes(Number(group)))
      .filter((d) => !location || (d.location_path || '') === location || (d.location_path || '').startsWith(location + ' / '))
      .filter((d) => !onlineOnly || tileStatus(d) === 'ONLINE')
      .sort((a, b) => (onWall.has(a.id) ? 1 : 0) - (onWall.has(b.id) ? 1 : 0));   // selectable devices first
    count.textContent = `${rows.length} of ${state.devices.length}`;
    if (!rows.length) list.append(h('div', { class: 'wsel-empty faint', text: state.devices.length ? 'No device matches these filters.' : 'There are no devices in the fleet yet. Add devices under Devices.' }));
    rows.forEach((d) => {
      const p = onWall.get(d.id);
      const current = here && here.device_id === d.id;
      const taken = p != null && !current;
      const row = h('div', { class: 'wsel-row' + (taken ? ' taken' : '') + (current ? ' current' : ''), role: 'option', 'aria-selected': current ? 'true' : 'false', tabindex: taken ? -1 : 0 },
        h('div', { class: 'wsel-main' }, h('div', { class: 'wsel-name', text: d.room_name }),
          h('div', { class: 'wsel-meta' }, [d.platform, d.model && d.model !== d.platform ? d.model : '', d.location_path, d.ip].filter(Boolean).join('  ·  '))),
        h('div', { class: 'wsel-side' }, statusDot(tileStatus(d)),
          taken ? h('button', { class: 'wsel-jump', type: 'button', text: `ALREADY ON THIS WALL — SLOT ${p}`, title: `Go to slot ${p}`, onclick: (e) => { e.stopPropagation(); m.close(); onJump(p); } }) : null,
          current ? h('span', { class: 'wsel-cur', text: 'THIS SLOT' }) : null));
      if (!taken) {
        row.addEventListener('click', () => pick(d));
        row.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); pick(d); } });
      }
      list.append(row);
    });
  }
  redrawSeg();
  const m = openModal({ title: title || `Select device for slot ${String(position).padStart(2, '0')}`, wide: true,
    body: [h('div', { class: 'wsel-tools' }, search, seg, groupSel, locSel, h('label', { class: 'wsel-online' }, onl, 'Online only'), count), list],
    footer: [h('button', { class: 'btn quiet', type: 'button', text: 'Cancel', onclick: () => m.close() })] });
  draw();
  setTimeout(() => search.focus(), 30);
  return m;
}
