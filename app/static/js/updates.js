import { h, clear, toast, openModal, busy, timeAgo } from './ui.js';
import { api } from './api.js';

// IN-APP UPDATES (0.14.0). The server checks GitHub Releases; this shows "Update available" in the sidebar,
// installs on request and reloads the page once the new version is running. Data and pairings are kept.
let info = null;
let installing = false;
const listeners = new Set();

async function load() {
  try { info = await api.get('/update'); } catch (e) { return; }
  renderSlot();
  listeners.forEach((fn) => { try { fn(info); } catch (e) { console.error(e); } });
}

function renderSlot() {
  const slot = document.getElementById('update-slot');
  if (!slot) return;
  clear(slot);
  if (!info || !info.available || installing) { slot.classList.add('hidden'); return; }
  slot.classList.remove('hidden');
  slot.append(h('button', { class: 'update-pill', type: 'button', title: `Version ${info.latest} is available`, onclick: showUpdateDialog },
    h('span', { class: 'dot', style: { background: 'var(--accent)' } }),
    h('span', null, h('b', { text: 'Update available' }), h('small', { text: ` v${info.latest}` }))));
}

export function showUpdateDialog() {
  if (!info) return;
  const notes = (info.notes || '').trim();
  const m = openModal({
    title: 'Update available',
    name: `Version ${info.latest}`,
    sub: `you have ${info.current}`,
    body: [
      notes ? h('pre', { class: 'update-notes', text: notes }) : h('p', { class: 'dim', text: 'No release notes were published.' }),
      h('p', { class: 'dim', style: { marginTop: '10px' }, text: info.can_install
        ? 'The update downloads, is checked, installs and restarts the app by itself. Devices, pairings, accounts and settings are kept.'
        : info.install_hint || '' }),
    ],
    footer: [
      h('button', { class: 'btn quiet', type: 'button', text: 'Later', onclick: () => m.close() }),
      info.can_install ? h('button', { class: 'btn primary', type: 'button', text: 'Install and restart',
        onclick: (e) => busy(e.currentTarget, async () => { await installUpdate(); m.close(); }) }) : null,
    ],
  });
}

export async function installUpdate() {
  try {
    await api.post('/update/install');
  } catch (e) {
    toast(e.message || 'The update could not be installed', 'error', 6000);
    load();
    return;
  }
  installing = true;
  renderSlot();
  const target = info && info.latest;
  const overlay = h('div', { class: 'update-overlay' },
    h('div', { class: 'update-box' },
      h('div', { class: 'spinner', 'aria-hidden': 'true' }),
      h('h2', { text: `Installing version ${target}` }),
      h('p', { class: 'dim', text: 'The app closes, updates and starts again. This page reloads by itself - keep it open.' })));
  document.body.append(overlay);
  const started = Date.now();
  const poll = async () => {
    try {
      const r = await fetch('/api/health', { cache: 'no-store' });
      const d = await r.json();
      if (d.version && d.version !== (info && info.current)) { location.reload(); return; }
    } catch (e) { /* server is restarting */ }
    if (Date.now() - started > 5 * 60 * 1000) {
      clear(overlay.firstChild).append(h('h2', { text: 'The update is taking longer than expected' }),
        h('p', { class: 'dim', text: 'Start the app again from the Start menu. If the old version opens, the update did not finish - try again from About.' }));
      return;
    }
    setTimeout(poll, 2000);
  };
  setTimeout(poll, 4000);
}

// Section for the About page: version, last check and a "Check for updates" button.
export function updatesPanel() {
  const box = h('div', { class: 'update-panel' });
  const draw = () => {
    clear(box);
    if (!info) { box.append(h('span', { class: 'dim', text: 'Update status unavailable.' })); return; }
    const line = info.available ? `Version ${info.latest} is available.` : (info.message || 'Not checked yet.');
    box.append(
      h('div', { class: 'update-line' },
        h('b', { text: 'Updates' }),
        h('span', { class: info.available ? '' : 'dim', text: line }),
        info.checked_at ? h('span', { class: 'faint', text: `checked ${timeAgo(info.checked_at)}` }) : null),
      h('div', { class: 'update-actions' },
        h('button', { class: 'btn', type: 'button', text: 'Check for updates', disabled: !info.enabled,
          onclick: (e) => busy(e.currentTarget, async () => {
            try { info = await api.post('/update/check'); } catch (err) { toast(err.message, 'error'); }
            renderSlot(); draw();
            if (info && !info.available && info.state === 'UP_TO_DATE') toast('You have the latest version', 'success');
          }) }),
        info.available ? h('button', { class: 'btn primary', type: 'button', text: info.can_install ? 'Install update' : "What's new", onclick: showUpdateDialog }) : null),
      info.can_install ? null : h('div', { class: 'faint', style: { fontSize: '12px', marginTop: '6px' }, text: info.install_hint || '' }));
  };
  draw();
  listeners.add(draw);
  return box;
}

export function mountUpdates() {
  load();
  setInterval(load, 60000);   // local call only; the server itself asks GitHub every 6 hours
}
