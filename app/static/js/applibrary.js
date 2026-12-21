import { api } from './api.js';
import { h, clear, toast, busy } from './ui.js';
import { state, on, deviceById, loadFavourites } from './state.js';

// STREAMING APP LIBRARY (0.24.0): tick the apps you use and they become buttons on the remotes.
// ✓ = the id is confirmed (Apple's own list, a public reference, or read from one of YOUR devices);
// ? = the id these apps usually have, not yet confirmed: "Read from Apple TV" takes the exact bundle ID your Apple
// TVs report, and "Test" opens the app on a Google TV and reads back what the TV says is on screen.
const SRC = { 'apple-docs': "Apple's list of Apple TV app bundle IDs", published: 'a public reference that shows it working',
  'built-in': 'confirmed on this fleet earlier', 'your-apple-tv': 'read from your Apple TV', 'your-google-tv': 'tested on your Google TV' };

export function libraryPanel({ selectedIds }) {
  const L = { apps: [], cats: [], q: '', cat: '', ticked: false, installed: null, others: [] };
  const list = h('div', { class: 'alib-list' });
  const status = h('div', { class: 'page-note', role: 'status', 'aria-live': 'polite' });
  const search = h('input', { type: 'search', placeholder: 'Find an app', 'aria-label': 'Find an app', oninput: (e) => { L.q = e.target.value.trim().toLowerCase(); draw(); } });
  const catSel = h('select', { 'aria-label': 'Category', onchange: (e) => { L.cat = e.target.value; draw(); } });
  const tickedOnly = h('input', { type: 'checkbox', onchange: (e) => { L.ticked = e.target.checked; draw(); } });
  const readBtn = h('button', { class: 'btn', type: 'button', title: 'Read the installed apps from the selected Apple TVs (or every online paired Apple TV) and confirm each bundle ID', onclick: (e) => busy(e.currentTarget, readApple) }, 'Read from Apple TV');

  const appleTargets = () => {
    const sel = selectedIds().map(deviceById).filter((d) => d && d.provider !== 'ANDROID_TV');
    if (sel.length) return sel.map((d) => d.id);
    return state.devices.filter((d) => d.provider !== 'ANDROID_TV' && String(d.status).toLowerCase() === 'online' && d.paired !== false && (d.lifecycle || 'ACTIVE') === 'ACTIVE').map((d) => d.id);
  };
  const googleTarget = () => {
    const sel = selectedIds().map(deviceById).filter((d) => d && d.provider === 'ANDROID_TV');
    return (sel[0] || state.devices.find((d) => d.provider === 'ANDROID_TV' && String(d.status).toLowerCase() === 'online' && d.paired)) || null;
  };

  async function load() {
    try {
      const d = await api.get('/app-library');
      L.apps = d.apps; L.cats = d.categories;
      clear(catSel); catSel.append(h('option', { value: '', text: 'All categories' }), ...L.cats.map((c) => h('option', { value: c, text: c, selected: c === L.cat })));
      draw();
    } catch (e) { status.textContent = e.message; }
  }
  async function tick(a, onRemote) {
    try {
      const r = await api.post(`/app-library/${a.id}/remote`, { on: onRemote });
      Object.assign(a, r.app);
      await loadFavourites();
      toast(onRemote ? `${a.name} added to the remote` : `${a.name} removed from the remote`, 'ok');
      draw();
    } catch (e) { toast(e.message, 'error'); draw(); }
  }
  async function readApple() {
    const ids = appleTargets();
    if (!ids.length) { toast('No online paired Apple TV to read from - select one on the left', 'warn'); return; }
    status.textContent = `Reading the installed apps from ${ids.length} Apple TV${ids.length === 1 ? '' : 's'}…`;
    try {
      const r = await api.post('/app-library/read-apple', { device_ids: ids });
      L.apps = r.apps; L.installed = { counts: r.installed, of: r.answered }; L.others = r.others;
      const parts = [`${r.confirmed.length} library apps found on ${r.answered} of ${r.asked} Apple TV${r.asked === 1 ? '' : 's'} - their bundle IDs are now confirmed`];
      if (r.changed.length) parts.push(`${r.changed.length} corrected (${r.changed.map((c) => `${c.name}: ${c.now}`).join(', ')})`);
      if (r.failed.length) parts.push(`no answer from ${r.failed.map((f) => f.name).join(', ')}`);
      if (r.others.length) parts.push(`${r.others.length} other apps are listed at the bottom of this page after "Get applications"`);
      status.textContent = parts.join(' · ');
      await loadFavourites();
      draw();
    } catch (e) { status.textContent = e.message; toast(e.message, 'error'); }
  }
  async function testGoogle(a, btn) {
    const d = googleTarget();
    if (!d) { toast('Select a paired Google TV on the left to test on', 'warn'); return; }
    await busy(btn, async () => {
      status.textContent = `Opening ${a.name} on ${d.room_name} and waiting for the TV to report it…`;
      try {
        const r = await api.post(`/app-library/${a.id}/test-google`, { device_id: d.id });
        if (r.ok) { Object.assign(a, r.app); status.textContent = `${a.name} opened on ${d.room_name} (the TV reports ${r.package}) - confirmed for Google TV.`; draw(); }
        else status.textContent = `${a.name} on ${d.room_name}: ${r.message}`;
      } catch (e) { status.textContent = e.message; }
    });
  }

  const badge = (label, id, ok, src, none) => {
    if (!id) return h('span', { class: 'alib-b none', text: none, title: 'No version of this app for that platform' });
    return h('span', { class: `alib-b ${ok ? 'ok' : 'q'}`, text: `${label} ${ok ? '✓' : '?'}`,
      title: `${id}\n${ok ? `Confirmed: ${SRC[src] || src}` : 'Not yet confirmed - the usual id for this app'}` });
  };
  function row(a) {
    const box = h('input', { type: 'checkbox', checked: a.on_remote, 'aria-label': `${a.name} on the remote`, onchange: (e) => tick(a, e.target.checked) });
    const inst = L.installed && L.installed.counts[a.id] ? h('span', { class: 'alib-inst', text: `on ${L.installed.counts[a.id]}/${L.installed.of}`, title: 'Apple TVs that have this app installed' }) : null;
    const test = a.android_id ? h('button', { class: 'btn small quiet', type: 'button', text: 'Test', title: 'Open it on a Google TV and check the TV reports it' }) : null;
    if (test) test.onclick = () => testGoogle(a, test);
    return h('div', { class: 'alib-row' + (a.on_remote ? ' on' : '') },
      h('label', { class: 'alib-main' }, box, h('span', { class: 'alib-name', text: a.name }), inst),
      badge('Apple TV', a.apple_id, a.apple_confirmed, a.apple_src, 'No Apple TV app'),
      badge('Google TV', a.android_id, a.android_confirmed, a.android_src, 'No Google TV app'),
      test || h('span'),
      h('details', { class: 'alib-adv' }, h('summary', { text: 'IDs' }),
        h('div', { class: 'mono sm', text: `Apple TV: ${a.apple_id || '-'}` }),
        h('div', { class: 'mono sm', text: `Google TV: ${a.android_id || '-'}${a.android_package && a.android_package !== a.android_id ? `  (reports ${a.android_package})` : ''}` }),
        a.note ? h('div', { class: 'faint sm', text: a.note }) : null));
  }
  function draw() {
    clear(list);
    const shown = L.apps.filter((a) => (!L.cat || a.category === L.cat) && (!L.ticked || a.on_remote)
      && (!L.q || a.name.toLowerCase().includes(L.q) || (a.aliases || []).some((x) => x.toLowerCase().includes(L.q))));
    if (!shown.length) { list.append(h('div', { class: 'faint', text: 'No apps match.' })); return; }
    for (const c of L.cats) {
      const inCat = shown.filter((a) => a.category === c);
      if (!inCat.length) continue;
      list.append(h('div', { class: 'alib-cat', text: c }), ...inCat.map(row));
    }
    const n = L.apps.filter((a) => a.on_remote).length;
    countEl.textContent = `${n} on the remote`;
  }
  const countEl = h('span', { class: 'faint' });
  const el = h('div', { class: 'panel alib' },
    h('div', { class: 'toolbar', style: { marginBottom: '6px' } }, h('h3', { class: 'section-title', text: 'Streaming app library', style: { margin: 0 } }), h('span', { class: 'spacer' }), countEl),
    h('div', { class: 'page-note', text: 'Tick the apps you use and each one becomes a button on the remotes (the Screen Wall remote too). ✓ means the id is confirmed; ? means it is the id these apps usually have and still needs confirming. "Read from Apple TV" takes the exact bundle IDs your Apple TVs report; "Test" opens an app on a Google TV and checks the TV reports it.' }),
    h('div', { class: 'toolbar alib-tools' }, search, catSel, h('label', { class: 'check dim' }, tickedOnly, 'Ticked only'), h('span', { class: 'spacer' }), readBtn),
    status, list);
  const offs = [on('favourites', () => { load(); })];
  load();
  return { el, destroy() { offs.forEach((f) => f()); } };
}
