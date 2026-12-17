import { h, clear } from './ui.js';
import { shell } from './shell.js';
import { state } from './state.js';
import { updatesPanel } from './updates.js';

// ABOUT: who makes the product. The Lines Dev identity is permanent; the installation (site) logo is separate.
export const aboutPage = {
  id: 'about', label: 'About',
  render(root) {
    shell.setPage({ title: 'About' });
    const s = state.status || {};
    const b = (s.brand || state.branding || {});
    const row = (k, v) => [h('dt', { text: k }), h('dd', { class: 'mono-dd', text: v || '—' })];
    root.append(h('div', { class: 'about' },
      h('img', { class: 'about-logo', src: '/static/brand/lines-dev-logo.png', alt: 'Lines Dev Ltd', width: 480, height: 333 }),
      h('div', { class: 'about-main' },
        h('h2', { text: 'Streaming Device Fleet Controller' }),
        h('div', { class: 'about-dev', text: 'Developed by Lines Dev Ltd' }),
        h('p', { class: 'dim', text: 'Local control and management of Apple TV and Google TV fleets. Everything runs on this computer; no cloud service is involved.' }),
        h('dl', { class: 'dl about-dl' },
          ...row('Version', s.app_version),
          ...row('pyatv', s.pyatv_version),
          ...row('androidtvremote2', s.androidtv_version),
          ...row('Python', s.python_version),
          ...row('Installation', (b.site_name || '').trim() || 'Not named (Settings)')),
        updatesPanel(),
        h('div', { class: 'copy about-copy', text: '© 2026 Lines Dev Ltd. All rights reserved.' }),
        h('div', { class: 'faint', style: { marginTop: '14px', fontSize: '12px' }, text: 'The installation name and logo set under Settings identify this property. They never replace the Lines Dev product identity.' }))));
  },
};
