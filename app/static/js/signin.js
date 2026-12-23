// SIGN-IN STATUS (0.28.0): which apps are signed in on which TVs, the codes waiting, and the daily check.
import { h, clear, toast } from './ui.js';
import { api } from './api.js';
import { shell } from './shell.js';
import { state } from './state.js';

const S = { root: null, apps: [], results: [], reader: null, sched: null, pickDev: new Set(), pickApp: new Set(), job: null, timer: null, filter: '' };
const LABEL = { SIGNED_IN: 'Signed in', NEEDS_CODE: 'Needs code', SIGNED_OUT: 'Signed out', UNKNOWN: 'Not sure', NOT_OPENED: 'Not installed?',
  NOT_READABLE: 'Can\'t read screen', OFF: 'Off', BUSY: 'In use', ERROR: 'Error' };
const CLS = { SIGNED_IN: 'ok', NEEDS_CODE: 'need', SIGNED_OUT: 'bad', UNKNOWN: 'unk', NOT_OPENED: 'unk', NOT_READABLE: 'unk', OFF: 'off', BUSY: 'off', ERROR: 'bad' };
const STORE = 'signin.pick';

function remember() { try { localStorage.setItem(STORE, JSON.stringify({ d: [...S.pickDev], a: [...S.pickApp] })); } catch { /* private mode */ } }
function recall() { try { const v = JSON.parse(localStorage.getItem(STORE) || '{}'); S.pickDev = new Set(v.d || []); S.pickApp = new Set(v.a || []); } catch { /* ignore */ } }

async function load() {
  const [a, st, sc] = await Promise.all([api.get('/signin/apps'), api.get('/signin/status'), api.get('/signin/schedule')]);
  S.apps = a.apps; S.reader = a.reader; S.results = st.results; S.sched = sc;
  if (!S.pickApp.size) [...new Set(S.results.map((r) => r.app_id))].forEach((x) => S.pickApp.add(x));
  if (!S.pickApp.size) {            // 0.29.0: start with the apps chosen in the App library
    const fav = state.favourites || [];
    S.apps.filter((a) => fav.some((f) => (f.bundle_id && f.bundle_id === a.apple_id) || (f.android_id && f.android_id === a.android_id))).forEach((a) => S.pickApp.add(a.id));
  }
  draw();
}

const resultFor = (d, a) => S.results.find((r) => r.device_id === d && r.app_id === a);
const devName = (id) => (state.devices.find((d) => d.id === id) || {}).room_name || `TV ${id}`;
const appName = (id) => (S.apps.find((a) => a.id === id) || {}).name || id;

function copy(text) { navigator.clipboard?.writeText(text).then(() => toast('Copied')); }
async function openUrl(u) { try { await api.post('/signin/open', { url: u }); toast('Opened in your browser'); } catch (e) { toast(e.message || 'Could not open'); } }

function chooser() {
  const tvs = state.devices.filter((d) => d.provider === 'APPLE_TV' || d.provider === 'ANDROID_TV');
  const devBox = h('div', { class: 'si-pick' }, h('div', { class: 'si-pick-head' }, h('b', { text: 'TVs' }),
    h('button', { class: 'btn ghost sm', type: 'button', text: 'All', onclick: () => { tvs.forEach((d) => S.pickDev.add(d.id)); remember(); draw(); } }),
    h('button', { class: 'btn ghost sm', type: 'button', text: 'None', onclick: () => { S.pickDev.clear(); remember(); draw(); } })),
  h('div', { class: 'si-list' }, tvs.length ? null : h('p', { class: 'muted', style: 'padding:6px' }, 'No TVs yet. ', h('a', { href: '#/setup', text: 'Find TVs' })),
    ...tvs.map((d) => h('label', { class: 'si-item' },
    h('input', { type: 'checkbox', checked: S.pickDev.has(d.id), onchange: (e) => { e.target.checked ? S.pickDev.add(d.id) : S.pickDev.delete(d.id); remember(); count(); } }),
    h('span', { text: d.room_name || d.name }), h('small', { text: d.provider === 'APPLE_TV' ? 'Apple TV' : 'Google TV' })))));
  const q = h('input', { type: 'search', placeholder: 'Find an app', value: S.filter, oninput: (e) => { S.filter = e.target.value.toLowerCase(); drawApps(); } });
  const appList = h('div', { class: 'si-list' });
  const drawApps = () => {
    clear(appList);
    S.apps.filter((a) => !S.filter || a.name.toLowerCase().includes(S.filter)).forEach((a) => appList.append(h('label', { class: 'si-item' },
      h('input', { type: 'checkbox', checked: S.pickApp.has(a.id), onchange: (e) => { e.target.checked ? S.pickApp.add(a.id) : S.pickApp.delete(a.id); remember(); count(); } }),
      h('span', { text: a.name }), a.known ? h('small', { text: '✓ known', title: 'This app\'s sign-in screens are known, so the answer is surer' }) : null)));
  };
  drawApps();
  const appBox = h('div', { class: 'si-pick' }, h('div', { class: 'si-pick-head' }, h('b', { text: 'Apps' }), q,
    h('button', { class: 'btn ghost sm', type: 'button', text: 'None', onclick: () => { S.pickApp.clear(); remember(); draw(); } })), appList);
  const n = h('span', { class: 'si-count' });
  const count = () => { n.textContent = `${S.pickDev.size} TV${S.pickDev.size === 1 ? '' : 's'} × ${S.pickApp.size} app${S.pickApp.size === 1 ? '' : 's'}`; };
  count();
  const conc = h('select', { 'aria-label': 'TVs at once' }, ...[1, 2, 4, 6, 8].map((v) => h('option', { value: v, text: `${v} at once`, selected: v === 4 })));
  const skip = h('input', { type: 'checkbox', checked: true });
  const go = h('button', { class: 'btn primary', type: 'button', text: 'Check now', disabled: !S.reader?.available, onclick: () => start(+conc.value, skip.checked) });
  return h('section', { class: 'card si-choose' }, h('h3', { text: 'Check sign-in' }),
    h('p', { class: 'muted', text: 'Each chosen TV opens each chosen app, reads the screen, and goes back to Home. Several TVs are checked at the same time.' }),
    S.reader && !S.reader.available ? h('p', { class: 'warn', text: 'Screen reading is not available: ' + S.reader.reason }) : null,
    h('div', { class: 'si-grid2' }, devBox, appBox),
    h('div', { class: 'si-actions' }, n, conc, h('label', { class: 'si-skip' }, skip, ' Skip TVs someone is using'), go));
}

async function start(concurrency, skipBusy) {
  if (!S.pickDev.size || !S.pickApp.size) return toast('Choose at least one TV and one app');
  try {
    S.job = await api.post('/signin/check', { device_ids: [...S.pickDev], app_ids: [...S.pickApp], skip_busy: skipBusy, concurrency });
    poll();
  } catch (e) { toast(e.message || 'Could not start'); }
}

async function poll() {
  clearTimeout(S.timer);
  if (!S.root || !S.job) return;
  try { S.job = await api.get(`/signin/jobs/${S.job.id}`); } catch { return; }
  if (S.job.finished) { const st = await api.get('/signin/status'); S.results = st.results; toast('Sign-in check finished'); S.job.done = S.job.total; draw(); S.job = null; return; }
  drawProgress();
  S.timer = setTimeout(poll, 1500);
}

let progEl = null;
function drawProgress() {
  if (!progEl) return;
  clear(progEl);
  if (!S.job) return;
  const cur = Object.entries(S.job.current).map(([d, a]) => `${devName(+d)}: ${a}`).join(' · ');
  progEl.append(h('div', { class: 'si-bar' }, h('i', { style: `width:${S.job.total ? (100 * S.job.done / S.job.total) : 0}%` })),
    h('div', { class: 'si-prog-text' }, h('span', { text: `${S.job.done} of ${S.job.total} checked` }), h('small', { class: 'muted', text: cur }),
      h('button', { class: 'btn ghost sm', type: 'button', text: 'Stop', onclick: async () => { await api.post(`/signin/jobs/${S.job.id}/cancel`, {}); toast('Stopping after the apps open now'); } })));
}

function codes() {
  const waiting = S.results.filter((r) => r.state === 'NEEDS_CODE');
  if (!waiting.length) return null;
  return h('section', { class: 'card si-codes' }, h('h3', { text: `Codes waiting (${waiting.length})` }),
    h('p', { class: 'muted', text: 'Open the address on a computer or phone that is signed in to that service and type the code. Codes run out after a few minutes; check again for a fresh one.' }),
    h('table', { class: 'si-table' }, h('tbody', {}, ...waiting.map((r) => h('tr', {},
      h('td', { text: devName(r.device_id) }), h('td', { text: appName(r.app_id) }),
      h('td', {}, h('code', { class: 'si-code', text: r.code })),
      h('td', { text: r.url || '' }),
      h('td', {}, h('button', { class: 'btn ghost sm', type: 'button', text: 'Copy code', onclick: () => copy(r.code) }),
        r.url ? h('button', { class: 'btn ghost sm', type: 'button', text: 'Open page', onclick: () => openUrl(r.url) }) : null),
      h('td', { class: 'muted', text: (r.checked_at || '').replace('T', ' ').slice(0, 16) }))))));
}

function matrix() {
  const devs = [...new Set(S.results.map((r) => r.device_id))];
  const apps = [...new Set(S.results.map((r) => r.app_id))];
  if (!devs.length) return h('section', { class: 'card' }, h('h3', { text: 'Results' }), h('p', { class: 'muted', text: 'No checks yet. Choose TVs and apps above and press Check now.' }));
  const tally = {}; S.results.forEach((r) => { tally[r.state] = (tally[r.state] || 0) + 1; });
  return h('section', { class: 'card' }, h('h3', { text: 'Results' }),
    h('div', { class: 'si-tally' }, ...Object.entries(tally).map(([k, v]) => h('span', { class: 'si-chip ' + CLS[k], text: `${LABEL[k] || k}: ${v}` }))),
    h('div', { class: 'si-scroll' }, h('table', { class: 'si-table si-matrix' },
      h('thead', {}, h('tr', {}, h('th', { text: 'TV' }), ...apps.map((a) => h('th', { text: appName(a) })))),
      h('tbody', {}, ...devs.map((d) => h('tr', {}, h('th', { text: devName(d) }), ...apps.map((a) => {
        const r = resultFor(d, a);
        if (!r) return h('td', { class: 'muted', text: '—' });
        return h('td', {}, h('span', { class: 'si-chip ' + CLS[r.state], title: `${r.why || ''}\nChecked ${String(r.checked_at || '').replace('T', ' ')}`, text: LABEL[r.state] || r.state }),
          r.code ? h('code', { class: 'si-code sm', text: r.code }) : null);
      })))))));
}

function schedule() {
  const s = S.sched || {};
  const en = h('input', { type: 'checkbox', checked: !!s.enabled });
  const t = h('input', { type: 'time', value: s.time || '03:00' });
  const save = async () => {
    try {
      S.sched = await api.put('/signin/schedule', { enabled: en.checked, time: t.value, device_ids: [...S.pickDev], app_ids: [...S.pickApp] });
      toast(en.checked ? `Daily check saved for ${S.sched.time}` : 'Daily check turned off'); draw();
    } catch (e) { toast(e.message || 'Could not save'); }
  };
  return h('section', { class: 'card si-sched' }, h('h3', { text: 'Automatic daily check' }),
    h('p', { class: 'muted', text: 'Checks the TVs and apps ticked above once a day at this time (while the controller is open). Saving uses the current ticks.' }),
    h('div', { class: 'si-actions' }, h('label', {}, en, ' Check every day at '), t,
      h('button', { class: 'btn', type: 'button', text: 'Save', onclick: save }),
      h('span', { class: 'muted', text: s.enabled ? `On: ${s.device_ids.length} TVs × ${s.app_ids.length} apps${s.last_run ? ` · last run ${s.last_run}` : ''}` : 'Off' })));
}

function draw() {
  if (!S.root) return;
  clear(S.root);
  progEl = h('div', { class: 'si-prog' });
  S.root.append(chooser(), progEl, codes() || '', matrix(), schedule());
  drawProgress();
}

export const signinPage = {
  id: 'signin', label: 'Sign-in status',
  async render(root) {
    S.root = h('div', { class: 'si-page' });
    root.append(S.root);
    shell.setPage({ title: 'Sign-in status', meta: 'Which apps are signed in on each TV', actions: [] });
    recall();
    S.root.append(h('div', { class: 'muted', style: 'padding:24px 0', text: 'Loading…' }));
    await load();
    if (S.job) poll();                           // a check still running when the page was left
  },
  cleanup() { S.root = null; clearTimeout(S.timer); },
};
