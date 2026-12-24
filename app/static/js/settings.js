import { api } from './api.js';
import { h, toast, kv, busy } from './ui.js';
import { createNetworksPanel } from './networks.js';
import { loadSettings, loadBranding, loadStatus, loadDevices, state } from './state.js';
import { settingsTabs, renderSettingsTab } from './recovery.js';
import { openPalette } from './palette.js';
import { showSetupGuide } from './setupguide.js';
import { applyTheme, themeMode } from './theme.js';

export const settingsPage = {
  id: 'settings', label: 'Settings',
  async render(root) {
    this.root = root;
    const tab = location.hash.replace(/^#\//, '').split('/')[1] || 'general';
    if (['backup', 'data', 'support'].includes(tab)) { await renderSettingsTab(root, tab); return; }
    try { await loadSettings(); } catch (e) { toast(e.message, 'error'); }
    const s = state.settings;
    if (!s) return;
    const i = s.info;
    const auto = h('input', { type: 'checkbox', checked: s.auto_open_browser, onchange: async (e) => {
      try { await api.put('/settings', { auto_open_browser: e.target.checked }); toast('Saved', 'ok'); } catch (err) { toast(err.message, 'error'); }
    } });
    const interval = h('select', { 'aria-label': 'Refresh interval', onchange: async (e) => {
      try { await api.put('/settings', { refresh_interval: Number(e.target.value) }); toast('Saved', 'ok'); } catch (err) { toast(err.message, 'error'); }
    } }, [[0, 'Off'], [15, 'Every 15 seconds'], [30, 'Every 30 seconds'], [60, 'Every minute'], [120, 'Every 2 minutes'], [300, 'Every 5 minutes']]
      .map(([v, t]) => h('option', { value: v, text: t, selected: v === s.refresh_interval })));
    interval.value = String(s.refresh_interval);
    const bgd = h('input', { type: 'checkbox', checked: s.background_discovery === true || s.background_discovery === 'true', 'aria-label': 'Background device discovery', onchange: (e) => saveSetting({ background_discovery: e.target.checked }) });
    const saveSetting = async (body) => { try { await api.put('/settings', body); toast('Saved', 'ok'); } catch (err) { toast(err.message, 'error'); } };
    const conc = h('select', { 'aria-label': 'Scan speed', onchange: (e) => saveSetting({ scan_concurrency: Number(e.target.value) }) },
      [[32, 'Gentle (32 at a time)'], [64, 'Moderate (64)'], [128, 'Normal (128)'], [256, 'Fast (256)']].map(([v, t]) => h('option', { value: v, text: t })));
    conc.value = String(s.scan_concurrency || 128);
    if (conc.value !== String(s.scan_concurrency || 128)) conc.append(h('option', { value: s.scan_concurrency, text: `${s.scan_concurrency} at a time` })), conc.value = String(s.scan_concurrency);
    const tmo = h('select', { 'aria-label': 'Per-address wait', onchange: (e) => saveSetting({ scan_timeout_ms: Number(e.target.value) }) },
      [[400, '0.4 seconds'], [800, '0.8 seconds'], [1000, '1 second (default)'], [1500, '1.5 seconds'], [3000, '3 seconds']].map(([v, t]) => h('option', { value: v, text: t })));
    tmo.value = String(s.scan_timeout_ms || 1000);
    if (tmo.value !== String(s.scan_timeout_ms || 1000)) tmo.append(h('option', { value: s.scan_timeout_ms, text: `${s.scan_timeout_ms / 1000} seconds` })), tmo.value = String(s.scan_timeout_ms);
    const idle = h('select', { 'aria-label': 'Connection idle timeout', onchange: (e) => saveSetting({ connection_idle_seconds: Number(e.target.value) }) },
      [[60, '1 minute'], [300, '5 minutes'], [600, '10 minutes'], [1800, '30 minutes'], [3600, '1 hour']].map(([v, t]) => h('option', { value: v, text: t })));
    if (s.connection_idle_seconds && !Array.from(idle.options).some((o) => o.value === String(s.connection_idle_seconds))) idle.append(h('option', { value: s.connection_idle_seconds, text: `${s.connection_idle_seconds} seconds` }));
    idle.value = String(s.connection_idle_seconds || 300);
    const row = (k, v, mono) => h('tr', null, h('td', { text: k }), h('td', { class: mono ? 'mono' : '', text: v === null || v === undefined ? '—' : String(v) }));
    this.root.replaceChildren(
      h('div', { class: 'page-head' }, h('div', null, h('h2', { class: 'page-title', text: 'Settings' }))),
      settingsTabs('general'),
      h('div', { class: 'panel' }, h('h3', { class: 'section-title', text: 'Getting started' }),
        h('div', { class: 'opt' }, h('div', { class: 'opt-label' }, 'Setup guide', h('small', { text: 'The step-by-step list on the Overview: add TVs, pair, screen view, wall, apps, sign-in.' })),
          h('button', { class: 'btn small', type: 'button', text: 'Show setup guide', onclick: () => showSetupGuide() })),
        h('div', { class: 'opt' }, h('div', { class: 'opt-label' }, 'Setup wizard', h('small', { text: 'Find and pair TVs step by step, the same as on first start.' })),
          h('a', { class: 'btn small', href: '#/setup', text: 'Run setup wizard' })),
        (() => {   // 0.31.0: start with the computer
          const row = h('div', { class: 'opt' });
          const draw = (a) => {
            const cb = h('input', { type: 'checkbox', checked: !!a.enabled, disabled: !a.supported, 'aria-label': 'Start with the computer',
              onchange: async (e) => { try { draw(await api.put('/autostart', { enabled: e.target.checked })); toast(e.target.checked ? 'Starts with the computer (minimised)' : 'Will not start with the computer', 'ok'); } catch (err) { toast(err.message, 'error'); e.target.checked = !e.target.checked; } } });
            row.replaceChildren(h('div', { class: 'opt-label' }, 'Start with the computer',
              h('small', { text: a.supported ? 'Opens by itself, minimised, when you log in - so the Screen Wall, daily sign-in check and nightly backup keep running after a restart.' : `Not available here: ${a.reason.toLowerCase().replace('windows', 'Windows').replace('mac', 'Mac')}.` })), cb);
          };
          draw({ supported: false, enabled: false, reason: 'checking' });
          api.get('/autostart').then(draw).catch(() => {});
          return row;
        })()),
      (() => {     // 0.30.1: Appearance - match the computer, or always dark / light
        const cur = s.theme || themeMode();
        const seg = h('div', { class: 'seg', role: 'radiogroup', 'aria-label': 'Theme' });
        const opts = [['system', 'Match system'], ['dark', 'Dark'], ['light', 'Light']];
        const draw = (v) => { seg.replaceChildren(...opts.map(([k, t]) => h('button', { class: 'seg-btn' + (v === k ? ' on' : ''), type: 'button', role: 'radio', 'aria-checked': String(v === k), text: t,
          onclick: async () => { applyTheme(k); draw(k); try { await api.put('/settings', { theme: k }); s.theme = k; } catch (err) { toast(err.message, 'error'); } } }))); };
        draw(cur);
        return h('div', { class: 'panel' }, h('h3', { class: 'section-title', text: 'Appearance' }),
          h('div', { class: 'opt' }, h('div', { class: 'opt-label' }, 'Theme', h('small', { text: 'Match system follows your computer\u2019s light or dark mode and changes with it.' })), seg));
      })(),
      this.brandingPanel(),
      h('div', { class: 'panel' }, h('h3', { class: 'section-title', text: 'Network scanning' }),
        h('div', { class: 'opt' }, h('div', { class: 'opt-label' }, 'Scan speed', h('small', { text: 'How many addresses are checked at the same time. Lower it on slow or busy networks.' })), conc),
        h('div', { class: 'opt' }, h('div', { class: 'opt-label' }, 'Per-address wait', h('small', { text: 'How long to wait for each address. Raise it for slow links between networks.' })), tmo),
        h('div', { class: 'opt' }, h('div', { class: 'opt-label' }, 'Find TVs', h('small', { text: 'Search, results and diagnostics are on the Find TVs page.' })), h('a', { class: 'btn small', href: '#/discovery', text: 'Open Find TVs' }))),
      h('div', { class: 'panel' }, h('h3', { class: 'section-title', text: 'Discovery networks' }),
        h('p', { class: 'faint', style: { marginTop: 0 }, text: 'Find devices searches these networks for Apple TVs and Google TVs. Auto networks were detected on this computer; add the ranges where other devices live (CIDR, e.g. 10.20.30.0/24).' }),
        createNetworksPanel({ onScan: (n) => { state.pendingScan = n; location.hash = '#/discovery'; } }).el),
      h('div', { class: 'panel' }, h('h3', { class: 'section-title', text: 'Options' }),
        h('div', { class: 'opt' }, h('div', { class: 'opt-label' }, 'Start browser automatically', h('small', { text: 'Applies the next time the application is started.' })), h('label', { class: 'check' }, auto)),
        h('div', { class: 'opt' }, h('div', { class: 'opt-label' }, 'Refresh interval', h('small', { text: 'How often the fleet is checked for online / offline status (targeted scan, no connections).' })), interval),
        h('div', { class: 'opt' }, h('div', { class: 'opt-label' }, 'Background device discovery', h('small', { text: 'Lightweight: refreshes known devices and listens for Bonjour. Never sweeps networks.' })), h('label', { class: 'check' }, bgd)),
        h('div', { class: 'opt' }, h('div', { class: 'opt-label' }, 'Connection idle timeout', h('small', { text: 'A device session that has not been used for this long is closed cleanly; the next button press reconnects automatically.' })), idle),
        h('div', { class: 'opt' }, h('div', { class: 'opt-label' }, 'Google TV live status', h('small', { text: 'Keep one connection open to each paired Google TV so the wall shows what it is playing, whether it is in standby and its volume, and the first button press is instant. Off: Google TV connections close when idle like Apple TVs.' })),
          h('input', { type: 'checkbox', id: 'google-live', 'aria-label': 'Google TV live status', checked: s.google_live_status !== false, onchange: (e) => saveSetting({ google_live_status: e.target.checked }) }))),
      h('div', { class: 'panel' }, h('div', { class: 'toolbar', style: { marginBottom: '6px' } }, h('h3', { class: 'section-title', text: 'System', style: { margin: 0 } }), h('span', { class: 'spacer' }), h('a', { class: 'btn small quiet', href: '#/about', text: 'About Lines Dev', style: { textDecoration: 'none' } })),
        h('table', { class: 'settings-table' }, h('tbody', null,
          row('Application Version', i.app_version), row('Python Version', i.python_version),
          row('pyatv Version (Apple TV)', `${i.pyatv_version}${i.pyatv_pinned ? ` (pinned ${i.pyatv_pinned})` : ''}`),
          row('androidtvremote2 Version (Google / Android TV)', i.androidtv_available ? i.androidtv_version : 'Not installed'),
          row('Operating System', i.os), row('Database Location', i.database_path, true),
          row('Apple TV Credential Storage', `${i.credential_storage_path}${i.credential_storage_exists ? '' : '  (not created yet – no device paired)'}`, true),
          row('Google / Android TV Credential Storage', `${i.android_credential_path}${i.android_credential_exists ? '' : '  (not created yet – no device paired)'}`, true),
          row('Log Directory', i.log_directory, true), row('Server Address', i.server_address, true))),
        h('p', { class: 'faint', style: { marginTop: '14px' }, text: i.lan_exposed
          ? 'WARNING: the server is bound to a LAN address. Anyone on the network can control the devices.'
          : 'Local-only: the server accepts connections from this computer only. Credential contents are never displayed.' })),
      this.rolesPanel(), this.demoPanel(),
      h('div', { class: 'panel' }, h('h3', { class: 'section-title', text: 'Developer / advanced diagnostics' }),
        h('p', { class: 'faint', text: 'Normal operation never needs the command line. For support work, the same Apple TV layer is available as a command-line tool (atv.bat in the application folder):' }),
        h('pre', { class: 'code', text: 'atv.bat discover\natv.bat pair <ip>\natv.bat apps <ip>\natv.bat launch <ip> <bundle-id>\natv.bat native <ip>\natv.bat version' }),
        h('div', { style: { marginTop: '12px' } }, h('a', { class: 'btn', href: '#/setup', text: 'Run setup wizard again' }))));
  },
  brandingPanel() {
    const b = state.branding;
    const site = h('input', { type: 'text', maxLength: 60, value: b.site_name || '', placeholder: 'e.g. M/Y Example or Harbour Hotel', 'aria-label': 'System / site name' });
    const sys = h('input', { type: 'text', maxLength: 60, value: b.system_name || '', placeholder: 'Streaming device management', 'aria-label': 'Subtitle' });
    const locBox = h('textarea', { rows: 5, 'aria-label': 'Locations, one per line', value: (b.locations || []).join('\n') });
    const lines = (t) => t.split('\n').map((x) => x.trim()).filter(Boolean);
    const logoPrev = h('div', { class: 'logo-prev' });
    const drawLogo = () => {
      logoPrev.replaceChildren(state.branding.has_logo
        ? h('img', { src: `/api/branding/logo?v=${encodeURIComponent(state.branding.logo_version || '')}`, alt: 'Logo' })
        : h('span', { class: 'faint', text: 'No logo – the default mark is shown.' }));
    };
    drawLogo();
    const file = h('input', { type: 'file', accept: 'image/png,image/jpeg,image/svg+xml', class: 'hidden', onchange: (e) => {
      const f = e.target.files[0];
      if (!f) return;
      if (f.size > 1_000_000) { toast('Logo is too large (limit 1 mb)', 'warn'); return; }
      const fr = new FileReader();
      fr.onload = async () => {
        try { await api.post('/branding/logo', { data_url: fr.result }); await loadBranding(); await loadStatus(); drawLogo(); toast('Logo saved', 'ok'); }
        catch (err) { toast(err.message, 'error', 5000); }
      };
      fr.readAsDataURL(f);
      e.target.value = '';
    } });
    const save = h('button', { class: 'btn primary', type: 'button', text: 'Save branding', onclick: (e) => busy(e.currentTarget, async () => {
      try {
        await api.put('/branding', { site_name: site.value, system_name: sys.value, locations: lines(locBox.value) });
        await loadBranding(); await loadStatus(); toast('Saved', 'ok');
      } catch (err) { toast(err.message, 'error', 6000); }
    }) });
    return h('div', { class: 'panel' }, h('h3', { class: 'section-title', text: 'This installation' }),
      h('p', { class: 'faint', style: { marginTop: 0 }, text: 'Name this installation after your property. The product itself is “Streaming Device Fleet Controller”.' }),
      h('div', { class: 'row' },
        h('div', { class: 'field' }, h('label', { text: 'System / site name' }), site),
        h('div', { class: 'field' }, h('label', { text: 'Subtitle' }), sys)),
      h('div', { class: 'row' },
        h('div', { class: 'field' }, h('label', { text: 'Groups' }), h('div', null, h('a', { class: 'btn small', href: '#/groups', text: 'Open groups page' })), h('div', { class: 'hint', text: 'Groups are created and managed on their own page; a device of any platform can be in several.' })),
        h('div', { class: 'field' }, h('label', { text: 'Locations (one per line)' }), locBox)),
      h('div', { class: 'field' }, h('label', { text: 'Logo (PNG, JPEG or SVG, up to 1 MB)' }), logoPrev,
        h('div', { class: 'toolbar' }, file, h('button', { class: 'btn small', type: 'button', text: 'Choose logo…', onclick: () => file.click() }),
          h('button', { class: 'btn small quiet', type: 'button', text: 'Remove logo', onclick: async () => {
            try { await api.del('/branding/logo'); await loadBranding(); await loadStatus(); drawLogo(); toast('Logo removed', 'ok'); } catch (err) { toast(err.message, 'error'); }
          } }))),
      save);
  },
  // Roles are a foundation only: documented, listed here, NOT enforced yet. Every request is treated as an administrator.
  rolesPanel() {
    const body = h('div', { class: 'faint', text: 'Loading…' });
    api.get('/system/roles').then((r) => {
      const DESC = { OPERATOR: 'Remote control, launch applications, run saved actions', ENGINEER: 'Adds discovery, pairing, commissioning, diagnostics, maintenance, locations and tags', ADMINISTRATOR: 'Adds networks, accounts, backup and restore, import, device replacement' };
      body.replaceChildren(h('p', { class: 'rolenote', style: { margin: '0 0 6px' }, text: r.enforced ? 'Roles are enforced.' : 'Roles are defined for a later release and are not enforced in this version. Every user of this computer has full access.' }),
        ...(r.roles || []).map((x) => h('div', { class: 'kvrow' }, h('span', { text: x.charAt(0) + x.slice(1).toLowerCase() }), h('span', { class: 'faint', text: DESC[x] || '' }))));
      body.className = '';
    }).catch(() => { body.textContent = 'Roles could not be loaded.'; });
    return h('div', { class: 'panel' }, h('h3', { class: 'section-title', text: 'Roles' }), body);
  },
  // Demo mode: simulated devices only, in a separate temporary data folder. Never mixed with a real fleet.
  demoPanel() {
    const body = h('div', { class: 'faint', text: 'Loading…' });
    const draw = async () => {
      let d; try { d = await api.get('/demo/status'); } catch (e) { body.textContent = e.message; return; }
      body.className = '';
      if (!d.demo) { body.replaceChildren(h('p', { class: 'dim', style: { margin: 0, maxWidth: '72ch' }, text: 'Demo mode fills the controller with simulated devices for training and screenshots. It runs in a separate temporary data folder and is started on purpose: launch the application with --demo (or set ATVFC_DEMO=1). It is off now.' })); return; }
      const count = h('input', { type: 'number', min: 1, max: 1000, value: 30, 'aria-label': 'Simulated devices', style: { width: '80px' } });
      body.replaceChildren(h('p', { class: 'dim', style: { margin: '0 0 8px' }, text: `Demo mode is on. ${d.simulated_devices} simulated devices. They are always marked SIMULATED and never contact a real device.` }),
        h('div', { class: 'toolbar' }, count, h('button', { class: 'btn small', type: 'button', text: 'Add simulated devices', onclick: (e) => busy(e.currentTarget, async () => { try { const r = await api.post('/demo/populate', { count: Number(count.value) || 30 }); await loadDevices(); toast(`${r.created ?? ''} simulated devices added`, 'ok'); draw(); } catch (er) { toast(er.message, 'error'); } }) }),
          h('button', { class: 'btn small danger', type: 'button', text: 'Remove simulated devices', onclick: (e) => busy(e.currentTarget, async () => { try { await api.post('/demo/clear'); await loadDevices(); toast('Simulated devices removed', 'ok'); draw(); } catch (er) { toast(er.message, 'error'); } }) })));
    };
    draw();
    return h('div', { class: 'panel' }, h('h3', { class: 'section-title', text: 'Demo mode' }), body);
  },
  cleanup() {},
};
