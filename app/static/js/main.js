import { applyTheme } from './theme.js';
import { h, clear, tc, closeAllModals } from './ui.js';
import { icon } from './icons.js';
import { shell } from './shell.js';
import { state, on, loadDevices, loadStatus, loadFavourites, loadSettings, loadBranding } from './state.js';
import { wizardPage } from './wizard.js';
import { dashboardPage } from './dashboard.js';
import { fleetPage } from './fleet.js';
import { groupsPage } from './groups.js';
import { discoveryPage } from './discovery.js';
import { controlPage } from './control.js';
import { applicationsPage as appsPage, accountsPage } from './applications.js';
import { netflixPage } from './netflix.js';
import { diagnosticsPage } from './diagnostics.js';
import { settingsPage } from './settings.js';
import { closeDrawer } from './drawer.js';
import { aboutPage } from './about.js';
import { locationsPage } from './locations.js';
import { commissioningPage } from './commissioning.js';
import { activityPage } from './activity.js';
import { screenWallPage } from './screenwall.js';
import { screenLabPage } from './screenlab.js';
import { signinPage } from './signin.js';
import { ipadsPage } from './ipads.js';
import { maybeShowWhatsNew } from './whatsnew.js';
import { dbAttentionScreen } from './recovery.js';
import { mountNotifications } from './notifications.js';
import { mountUpdates } from './updates.js';
import './palette.js';

// Overview, Devices, Discovery, Groups, Control, Applications | Diagnostics, Settings.
// (The Netflix test page is Apple TV specific; it stays reachable at #/netflix from Applications.)
const NAV = [   // 0.29.0: grouped by what people come to do
  [dashboardPage, 'Overview', 'overview'],
  { head: 'Watch & control' }, [screenWallPage, 'Screen Wall', 'screenwall'], [controlPage, 'Control', 'control'], [signinPage, 'Sign-in status', 'check'],
  { head: 'TVs' }, [fleetPage, 'Devices', 'devices'], [groupsPage, 'Groups', 'groups'], [locationsPage, 'Locations', 'locations'],
  { head: 'iPads' }, [ipadsPage, 'iPad versions', 'ipads'],
  { head: 'Set up' }, [discoveryPage, 'Find TVs', 'discovery'], [screenLabPage, 'Screen setup', 'pair'], [commissioningPage, 'Commissioning', 'commissioning'],
  { head: 'Apps' }, [appsPage, 'Applications', 'applications'],
  'sep', [activityPage, 'Activity', 'activity'], [diagnosticsPage, 'Diagnostics', 'diagnostics'], [settingsPage, 'Settings', 'settings'],
];
const pages = NAV.filter(Array.isArray).map((n) => n[0]);
const byId = Object.fromEntries([...pages, accountsPage, wizardPage, netflixPage, aboutPage].map((p) => [p.id, p]));   // #/accounts still opens (Applications > Accounts)
byId.devices = fleetPage;     // #/devices is what people type for the Devices page (its own id is 'fleet')
let current = null;

function renderNav() {
  const nav = document.getElementById('nav');
  clear(nav);
  document.body.classList.toggle('in-wizard', current === wizardPage);
  const activeId = current === netflixPage ? 'applications' : current && current.id;
  NAV.forEach((n) => {
    if (n === 'sep') { nav.append(h('div', { class: 'nav-sep' })); return; }
    if (n.head) { nav.append(h('div', { class: 'nav-head', text: n.head })); return; }
    const [p, label, ic] = n;
    nav.append(h('a', { href: `#/${p.id}`, dataset: { page: p.id }, class: activeId === p.id ? 'active' : '', title: label, 'aria-current': activeId === p.id ? 'page' : false },
      icon(ic, 17), h('span', { text: label })));
  });
}

function renderBrand() {
  const b = state.status && state.status.brand ? state.status.brand : state.branding;
  const site = (b.site_name || '').trim();
  const rs = document.getElementById('rail-site');
  clear(rs);
  if (site || b.has_logo) {
    rs.classList.remove('hidden');
    rs.append(h('div', { class: 'rail-site-label', text: 'Installation' }));
    const line = h('div', { class: 'rail-site-line' });
    if (b.has_logo) line.append(h('img', { src: `/api/branding/logo?v=${encodeURIComponent(b.logo_version || '')}`, alt: '' }));
    if (site) line.append(h('span', { text: site, title: site }));
    rs.append(line);
  } else rs.classList.add('hidden');
  document.title = `${site ? site + ' – ' : ''}${b.product_name || 'Streaming Device Fleet Controller'}`;
}

function renderSysbar() {
  const bar = document.getElementById('sysbar');
  clear(bar);
  const s = state.status;
  if (!state.serverOk || !s) {
    bar.append(h('div', { class: 'sys-line' }, h('span', { class: 'dot red' }), h('span', { text: 'Server unreachable' })));
    return;
  }
  const ready = s.pyatv_pin_ok;
  if (s.demo_mode) bar.append(h('div', { class: 'sys-line', title: 'Demo mode: simulated devices only, separate temporary data' }, h('span', { class: 'dot', style: { background: 'var(--magenta)' } }), h('b', { text: 'Demo mode' })));
  bar.append(
    h('div', { class: 'sys-line', title: ready ? 'All components operational' : 'The installed pyatv is not the pinned version' },
      h('span', { class: `dot ${ready ? 'green' : 'amber'}` }), h('b', { text: ready ? 'System ready' : 'Check pyatv version' })),
    h('a', { class: 'rail-ver', href: '#/about', text: `v${s.app_version || ''}`, title: `pyatv ${s.pyatv_version || '?'} · androidtvremote2 ${s.androidtv_version || '?'}` }));
}

async function route() {
  const id = (location.hash.replace(/^#\//, '') || 'dashboard').split(/[/?]/)[0];
  // first run: nothing is set up yet, so start the wizard (a person can still skip setup)
  if (state.status && state.status.setup_complete === false && !location.hash && !state.devices.length) { location.hash = '#/setup'; return; }
  if (state.dbAttention) {   // DATABASE REQUIRES ATTENTION: nothing else is usable until the operator decides
    if (current && current.cleanup) { try { current.cleanup(); } catch (e) { console.error(e); } }
    current = null; renderNav(); shell.setPage({ title: 'Database requires attention' });
    dbAttentionScreen(document.getElementById('view'));
    return;
  }
  const page = byId[id] || dashboardPage;
  if (page !== current) closeAllModals();
  if (current && current.cleanup) { try { current.cleanup(); } catch (e) { console.error(e); } }
  closeDrawer();
  current = page;
  renderNav();
  shell.setPage({ title: tc(page.label || '') });
  const view = document.getElementById('view');
  clear(view);
  view.scrollTop = 0;
  await page.render(view);
  renderBrand();
}

async function refresh() {
  await Promise.allSettled([loadStatus(), loadDevices()]);
}

let lastAttention = false;
on('status', () => {
  renderSysbar(); renderBrand();
  const now = !!state.dbAttention;
  if (now !== lastAttention) { lastAttention = now; route(); }
});
on('branding', renderBrand);
on('devices', () => { if (current && current.onDevices) current.onDevices(); });

window.addEventListener('hashchange', route);
(async function boot() {
  renderNav(); renderSysbar(); mountNotifications(); mountUpdates();
  await Promise.allSettled([loadStatus(), loadDevices(), loadFavourites(), loadSettings(), loadBranding()]);
  if (state.settings && state.settings.theme) applyTheme(state.settings.theme);   // 0.30.1
  await route();
  if (!state.dbAttention) setTimeout(maybeShowWhatsNew, 800);     // 0.29.2: once after an update
  // Keep the sidebar and tables fresh. The server does the actual network scans on its own
  // schedule (Settings -> refresh interval); this only reads its database.
  setInterval(refresh, 6000);
})();
