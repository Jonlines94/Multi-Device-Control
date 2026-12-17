import { api } from './api.js';
import { h, clear, toast } from './ui.js';
import { icon } from './icons.js';
import { state, on, emit } from './state.js';
import { openDeviceById } from './palette.js';
import { fmtDate } from './fm.js';

// NOTIFICATION CENTRE: a bell in the command bar and a drawer. Notifications are stored on the server and
// deduplicated (one per condition), so they never depend on a toast having been seen.
let data = { notifications: [], unread: 0 };
let drawer = null, tab = 'unread', bellBtn = null, badge = null;
const SEV = { error: 'red', warn: 'amber', info: 'blue' };

export async function refreshNotifications() {
  try { data = await api.get('/notifications'); } catch (e) { return; }
  drawBell(); if (drawer) drawList();
}
function drawBell() {
  if (!bellBtn) return;
  const n = data.unread || 0;
  badge.textContent = n > 99 ? '99+' : String(n);
  badge.hidden = !n;
  bellBtn.title = n ? `${n} unread notification${n === 1 ? '' : 's'}` : 'Notifications';
  bellBtn.setAttribute('aria-label', bellBtn.title);
}
function apply(res) { if (res && res.notifications) { data = res; drawBell(); drawList(); } }

function drawList() {
  if (!drawer) return;
  const body = drawer.querySelector('.drawer-body'); clear(body);
  const list = data.notifications.filter((x) => (tab === 'unread' ? !x.is_read && !x.acknowledged : true));
  const head = h('div', { class: 'toolbar', style: { padding: '10px 0 4px', marginBottom: 0 } },
    h('div', { class: 'seg' }, [['unread', 'Unread'], ['all', 'All']].map(([k, l]) => h('button', { class: 'seg-btn' + (tab === k ? ' on' : ''), type: 'button', text: l, onclick: () => { tab = k; drawList(); } }))),
    h('span', { class: 'spacer' }),
    h('button', { class: 'btn tiny quiet', type: 'button', text: 'Mark all read', onclick: async () => apply(await api.post('/notifications/read', {})) }),
    h('button', { class: 'btn tiny quiet', type: 'button', text: 'Clear acknowledged', onclick: async () => { try { const r = await api.post('/notifications/clear'); apply(r); toast(`${r.cleared} cleared`, 'ok'); } catch (e) { toast(e.message, 'error'); } } }));
  body.append(head);
  if (!list.length) { body.append(h('div', { class: 'faint', style: { padding: '14px 0' }, text: tab === 'unread' ? 'Nothing needs your attention.' : 'No notifications.' })); return; }
  list.forEach((x) => body.append(h('div', { class: 'nrow' + (x.is_read ? ' read' : '') },
    h('div', { class: 'nt' }, h('span', { class: `dot ${SEV[x.severity] || 'blue'}` }), x.title),
    x.body ? h('div', { class: 'nb', text: x.body }) : null,
    h('div', { class: 'nf' },
      h('span', { text: fmtDate(x.updated_at) || 'UNKNOWN' }),
      x.count > 1 ? h('span', { text: `×${x.count}` }) : null,
      x.device_id ? h('button', { class: 'linkbtn', type: 'button', text: 'Open device', onclick: () => { closeNotifications(); openDeviceById(x.device_id); } }) : null,
      x.acknowledged ? h('span', { text: 'Acknowledged' }) : h('button', { class: 'linkbtn', type: 'button', text: 'Acknowledge', onclick: async () => apply(await api.post('/notifications/acknowledge', { ids: [x.id] })) }),
      !x.is_read && !x.acknowledged ? h('button', { class: 'linkbtn', type: 'button', text: 'Mark read', onclick: async () => apply(await api.post('/notifications/read', { ids: [x.id] })) }) : null))));
}

export function closeNotifications() {
  if (!drawer) return;
  const d = drawer; drawer = null; d.classList.remove('open'); document.removeEventListener('keydown', onKey);
  setTimeout(() => d.remove(), 240);
}
const onKey = (e) => { if (e.key === 'Escape' && !document.querySelector('.modal-back, .palette-back')) closeNotifications(); };

export function toggleNotifications() {
  if (drawer) { closeNotifications(); return; }
  drawer = h('aside', { class: 'drawer notif', role: 'dialog', 'aria-label': 'Notifications' },
    h('div', { class: 'drawer-head' }, h('div', { style: { flex: 1 } }, h('h2', { text: 'Notifications' }), h('div', { class: 'sub', text: 'Device and system conditions that need a person' })),
      h('button', { class: 'btn quiet icon', type: 'button', 'aria-label': 'Close', title: 'Close (Esc)', onclick: closeNotifications }, icon('close', 15))),
    h('div', { class: 'drawer-body' }));
  document.getElementById('drawer-root').append(drawer);
  document.addEventListener('keydown', onKey);
  requestAnimationFrame(() => requestAnimationFrame(() => drawer && drawer.classList.add('open')));
  drawList(); refreshNotifications();
}

export function mountNotifications() {
  const tools = document.getElementById('cmd-tools');
  badge = h('span', { class: 'bn', hidden: true });
  bellBtn = h('button', { class: 'btn quiet icon bell', type: 'button', onclick: toggleNotifications }, icon('bell', 16), badge);
  const pal = h('button', { class: 'btn quiet small', type: 'button', title: 'Find anything (Ctrl+K)', 'aria-label': 'Open command palette', onclick: () => import('./palette.js').then((m) => m.openPalette()) }, icon('search', 13), h('span', { class: 'dim', text: 'Ctrl+K', style: { fontSize: '11px' } }));
  tools.append(pal, bellBtn);
  drawBell();
  refreshNotifications();
  setInterval(refreshNotifications, 8000);
}
