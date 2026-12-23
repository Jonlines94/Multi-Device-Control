import { api } from './api.js';
import { h, clear } from './ui.js';
import { openDrawer } from './drawer.js';

// COMMAND PALETTE (CTRL+K): a finder for devices, locations, groups, applications, saved actions and pages.
// It is not an assistant: it matches what you type against names the fleet already has, nothing more.
const PAGES = [['Overview', 'dashboard'], ['Screen Wall', 'screenwall'], ['Control', 'control'], ['Sign-in status', 'signin'], ['Devices', 'fleet'],
  ['Groups', 'groups'], ['Locations', 'locations'], ['Find TVs', 'discovery'], ['Discovery', 'discovery'], ['Setup wizard', 'setup'], ['Screen setup', 'screenlab'],
  ['Commissioning', 'commissioning'], ['Applications', 'applications'], ['Accounts', 'accounts'], ['Activity', 'activity'], ['Diagnostics', 'diagnostics'],
  ['Settings', 'settings'], ['Backup and recovery', 'settings/backup'], ['Import and export', 'settings/data'], ['Support bundle', 'settings/support'], ['About', 'about']];
const SECTION = { devices: 'Devices', locations: 'Locations', groups: 'Groups', applications: 'Applications', actions: 'Saved actions', pages: 'Pages' };

let P = null;

export function openDeviceById(id) {
  const go = () => openDrawer(id);
  if (location.hash.replace(/^#\//, '').split('/')[0] !== 'fleet') { location.hash = '#/fleet'; setTimeout(go, 220); } else go();
}

function activate(kind, it) {
  if (kind === 'devices') openDeviceById(it.id);
  else if (kind === 'locations') location.hash = '#/locations';
  else if (kind === 'groups') location.hash = '#/groups';
  else if (kind === 'applications') location.hash = '#/applications';
  else if (kind === 'actions') location.hash = '#/dashboard';
  else if (kind === 'pages') location.hash = `#/${it.route || it.id}`;
}

export function closePalette() {
  if (!P) return;
  P.back.remove(); document.removeEventListener('keydown', P.onKey, true);
  if (P.prev && document.contains(P.prev)) { try { P.prev.focus(); } catch (e) { /* ignore */ } }
  P = null;
}

export function openPalette() {
  if (P) { closePalette(); return; }
  const prev = document.activeElement;
  const input = h('input', { type: 'text', placeholder: 'Find a device, location, group, application or page…', 'aria-label': 'Command palette', autocomplete: 'off', spellcheck: false, role: 'combobox', 'aria-expanded': 'true' });
  const list = h('div', { class: 'palette-list', role: 'listbox' });
  const back = h('div', { class: 'palette-back', onmousedown: (e) => { if (e.target === back) closePalette(); } },
    h('div', { class: 'palette', role: 'dialog', 'aria-label': 'Command palette' }, input, list,
      h('div', { class: 'palette-foot' }, h('span', { text: '↑ ↓ to move' }), h('span', { text: 'Enter to open' }), h('span', { text: 'Esc to close' }))));
  let items = [], idx = 0, seq = 0, timer = null;

  function draw() {
    clear(list);
    let last = '';
    if (!items.length) list.append(h('div', { class: 'palette-sec', text: input.value.trim() ? 'No matches' : 'Type to search' }));
    items.forEach((it, i) => {
      if (it.sec !== last) { last = it.sec; list.append(h('div', { class: 'palette-sec', text: SECTION[it.kind] })); }
      const row = h('div', { class: 'palette-item' + (i === idx ? ' on' : ''), role: 'option', 'aria-selected': i === idx ? 'true' : 'false' },
        h('span', { text: it.name }), it.detail ? h('span', { class: 'pd', text: it.detail }) : null);
      row.addEventListener('mousemove', () => { if (idx !== i) { idx = i; draw(); } });
      row.addEventListener('mousedown', (e) => { e.preventDefault(); pickItem(i); });
      list.append(row);
    });
    const on = list.querySelector('.palette-item.on'); if (on) on.scrollIntoView({ block: 'nearest' });
  }
  function pickItem(i) { const it = items[i]; if (!it) return; closePalette(); activate(it.kind, it); }
  function flatten(res) {
    const out = [];
    Object.keys(SECTION).forEach((k) => (res[k] || []).forEach((x) => out.push({ ...x, kind: k, sec: k })));
    return out;
  }
  function localPages(q) {
    const t = q.toLowerCase();
    return PAGES.filter(([n]) => !t || t.split(/\s+/).every((w) => n.toLowerCase().includes(w))).slice(0, 8).map(([n, r]) => ({ id: r, route: r, name: n, detail: 'Page', kind: 'pages', sec: 'pages' }));
  }
  async function search() {
    const q = input.value.trim(); const my = ++seq;
    if (!q) { items = localPages(''); idx = 0; draw(); return; }
    try {
      const res = await api.get(`/search?q=${encodeURIComponent(q)}`);
      if (my !== seq || !P) return;
      const pages = localPages(q);
      const server = flatten({ ...res, pages: [] });
      items = [...server, ...pages.filter((p) => !server.some((s) => s.kind === 'pages' && s.name === p.name))];
    } catch (e) { items = localPages(q); }
    idx = 0; draw();
  }
  input.addEventListener('input', () => { clearTimeout(timer); timer = setTimeout(search, 120); });
  const onKey = (e) => {
    if (!P) return;
    if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); closePalette(); }
    else if (e.key === 'ArrowDown') { e.preventDefault(); e.stopPropagation(); if (items.length) { idx = (idx + 1) % items.length; draw(); } }
    else if (e.key === 'ArrowUp') { e.preventDefault(); e.stopPropagation(); if (items.length) { idx = (idx - 1 + items.length) % items.length; draw(); } }
    else if (e.key === 'Enter') { e.preventDefault(); e.stopPropagation(); pickItem(idx); }
    else if (e.key === 'Tab') { e.preventDefault(); }
    else e.stopPropagation();    // while the palette is open, no other shortcut sees the key
  };
  document.addEventListener('keydown', onKey, true);
  P = { back, onKey, prev };
  document.body.append(back);
  items = localPages(''); draw();
  input.focus();
}

document.addEventListener('keydown', (e) => {
  if ((e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey && e.key.toLowerCase() === 'k') { e.preventDefault(); openPalette(); }
});
