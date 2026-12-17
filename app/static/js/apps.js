import { api } from './api.js';
import { h, clear, toast, busy, renderResults } from './ui.js';
import { state, on, roomName, loadFavourites, selectionLabel } from './state.js';
import { createTargets } from './targets.js';
import { runOperation, launchTask } from './operations.js';

// APPLICATIONS: app_list from the selected Apple TVs; launch on all selected at once.
export const appsPage = {
  id: 'applications', label: 'Applications',
  apps: null,        // merged list: [{name, bundle_id, count}]
  asked: 0,          // devices that answered the last GET APPLICATIONS
  failed: [],
  render(root) {
    this.targets = createTargets();
    this.favBox = h('div', { class: 'fav-grid' });
    this.table = h('div');
    this.results = h('div', { class: 'results hidden' });
    this.status = h('div', { class: 'page-note' });
    this.manual = h('input', { type: 'text', placeholder: 'com.example.App', 'aria-label': 'Bundle ID', autocomplete: 'off', spellcheck: false });
    this.manual.addEventListener('keydown', (e) => { if (e.key === 'Enter') this.launch(this.manual.value.trim()); });
    this.getBtn = h('button', { class: 'btn primary', type: 'button', text: 'Get applications', onclick: (e) => busy(e.currentTarget, () => this.fetchApps()) });
    this.launchInfo = h('div', { class: 'page-note' });
    this.targetLine = h('div', { class: 'sel-label', style: { marginBottom: '10px' } });

    root.append(
      h('div', { class: 'page-head' }, h('div', null, h('h2', { class: 'page-title', text: 'Applications' }),
        h('div', { class: 'page-note', text: 'Choose an application by name; each device launches its own version. Technical identifiers are under Advanced. Application launch is Apple TV only in this build: a Google TV in the selection reports “not supported” and the others still run.' }))),
      h('div', { class: 'split' }, this.targets.el,
        h('div', null,
          h('div', { class: 'panel' }, h('h3', { class: 'section-title', text: 'Applications' }), this.favBox,
            h('div', { class: 'page-note', text: 'Only Netflix is pre-set. Add others with the ☆ button after they appear in a list from one of your Apple TVs.' })),
          h('div', { class: 'panel' }, this.targetLine,
            h('details', { class: 'adv' }, h('summary', { text: 'Advanced: launch by technical identifier' }),
              h('div', { class: 'inline-form' }, this.manual,
                h('button', { class: 'btn', type: 'button', text: 'Launch on selected', onclick: () => this.launch(this.manual.value.trim()) })),
              this.launchInfo, this.results)),
          h('div', { class: 'panel' },
            h('div', { class: 'toolbar', style: { marginBottom: '10px' } }, h('h3', { class: 'section-title', text: 'Applications on the selected devices', style: { margin: 0 } }), h('span', { class: 'spacer' }), this.getBtn),
            this.status, this.table))));
    this.renderFavs(); this.renderTable();
    const target = () => { this.targetLine.textContent = state.selection.size ? `Target: ${selectionLabel()}` : 'Target: nothing selected yet – choose Apple TVs or whole groups'; };
    target();
    this.offs = [on('favourites', () => { this.renderFavs(); this.renderTable(); }), on('selection', target), on('groups', target), on('devices', target)];
    loadFavourites().catch(() => {});
  },
  selectedIds() { return [...state.selection]; },
  async fetchApps() {
    const ids = this.selectedIds();
    if (!ids.length) { toast('Select an Apple TV first', 'warn'); return; }
    this.status.textContent = `Requesting the app list from ${ids.length} Apple TV(s)…`;
    try {
      const data = await api.post('/command', { device_ids: ids, command: 'app_list' });
      const merged = new Map();
      let answered = 0; this.failed = [];
      for (const r of data.results) {
        if (!r.ok) { this.failed.push(r); continue; }
        answered += 1;
        for (const a of r.data.apps) {
          const m = merged.get(a.bundle_id) || { name: a.name, bundle_id: a.bundle_id, count: 0 };
          m.count += 1; merged.set(a.bundle_id, m);
        }
      }
      this.asked = answered;
      this.apps = [...merged.values()].sort((a, b) => (a.name || '').localeCompare(b.name || ''));
      this.status.textContent = `${this.apps.length} application(s) from ${answered} of ${ids.length} Apple TV(s)` +
        (this.failed.length ? ` – ${this.failed.map((f) => `${roomName(f.device_id) || f.name}: ${f.message}`).join('; ')}` : '');
      this.renderTable();
    } catch (e) { this.status.textContent = e.message; toast(e.message, 'error'); }
  },
  async launch(bundleId) {
    const ids = this.selectedIds();
    if (!bundleId) { toast('Enter a bundle ID', 'warn'); return; }
    if (!ids.length) { toast('Select an Apple TV first', 'warn'); return; }
    this.launchInfo.textContent = `Launching ${bundleId} on ${ids.length} Apple TV(s)…`;
    try {
      const data = await api.post('/command', { device_ids: ids, command: 'launch_app', params: { bundle_id: bundleId } });
      renderResults(this.results, data.results, { title: 'Launch', nameOf: (r) => roomName(r.device_id) || r.name });
      this.results.classList.remove('hidden');
      this.launchInfo.textContent = `Launch command accepted by ${data.summary.succeeded} of ${data.summary.total}. Please confirm visually that the app opened.`;
    } catch (e) { this.launchInfo.textContent = e.message; toast(e.message, 'error'); }
  },
  launchApp(app) {
    const ids = this.selectedIds();
    if (!ids.length) { toast('Select a device first', 'warn'); return; }
    runOperation({ title: `Launch ${app.name}`, sub: `${ids.length} device${ids.length === 1 ? '' : 's'}`, ids, task: launchTask(app) });
  },
  renderFavs() {
    clear(this.favBox);
    state.favourites.forEach((f) => {
      const droid = h('input', { type: 'text', class: 'mono', value: f.android_id || '', placeholder: 'e.g. com.example.app', 'aria-label': `${f.name} Google TV package`, spellcheck: false });
      const save = async () => { try { await api.post('/favourites', { bundle_id: f.bundle_id, name: f.name, android_id: droid.value.trim() }); await loadFavourites(); toast('Mapping saved', 'ok'); } catch (e) { toast(e.message, 'error'); } };
      this.favBox.append(h('div', { class: 'fav' },
        h('div', { class: 'fav-main' },
          h('div', null, h('div', { class: 'fav-name', text: f.name }),
            h('div', { class: 'fav-id', text: `Apple TV ${f.bundle_id ? '✓' : '–'}  ·  Google TV ${f.android_id ? '✓' : '–'}` })),
          h('button', { class: 'btn small primary', type: 'button', text: 'Launch', onclick: () => this.launchApp(f) }),
          f.bundle_id === 'com.netflix.Netflix' ? null :
            h('button', { class: 'btn small quiet', type: 'button', title: 'Remove application', text: '×', onclick: async () => { await api.del('/favourites/' + encodeURIComponent(f.bundle_id)); await loadFavourites(); } })),
        h('details', { class: 'adv' }, h('summary', { text: 'Advanced: technical identifiers' }),
          h('div', { class: 'mfield' }, h('span', { class: 'kv-label', text: 'Apple TV bundle ID' }), h('code', { class: 'mono sm', text: f.bundle_id })),
          h('div', { class: 'mfield' }, h('span', { class: 'kv-label', text: 'Google TV package' }), h('div', { class: 'inline-form' }, droid, h('button', { class: 'btn small', type: 'button', text: 'Save', onclick: save })),
            h('span', { class: 'mnote', text: 'Stored for when Google TV launch is enabled. Launching is not available on Google TV in this build.' })))));
    });
  },
  renderTable() {
    clear(this.table);
    if (!this.apps) { this.table.append(h('div', { class: 'faint', style: { padding: '14px 0' }, text: 'Press Get applications to read the app list from the selected Apple TVs.' })); return; }
    if (!this.apps.length) { this.table.append(h('div', { class: 'faint', text: 'No applications were returned.' })); return; }
    const favIds = new Set(state.favourites.map((f) => f.bundle_id));
    this.table.append(h('div', { class: 'tbl-wrap' }, h('table', { class: 'tbl' },
      h('thead', null, h('tr', null, h('th', { text: 'Application Name' }), h('th', { text: 'Bundle ID' }), h('th', { text: 'On', title: 'Apple TVs reporting this app' }), h('th', null))),
      h('tbody', null, this.apps.map((a) => h('tr', null,
        h('td', { text: a.name || '(no name)' }), h('td', { class: 'mono', text: a.bundle_id }),
        h('td', { class: 'num dim', text: `${a.count}/${this.asked}` }),
        h('td', { style: { textAlign: 'right', whiteSpace: 'nowrap' } },
          h('button', { class: 'btn small quiet', type: 'button', title: favIds.has(a.bundle_id) ? 'Already a favourite' : 'Add to favourites', disabled: favIds.has(a.bundle_id), text: favIds.has(a.bundle_id) ? '★' : '☆',
            onclick: async () => { await api.post('/favourites', { bundle_id: a.bundle_id, name: a.name || a.bundle_id }); await loadFavourites(); toast('Added to favourites', 'ok'); } }),
          ' ', h('button', { class: 'btn small', type: 'button', text: 'Launch', onclick: () => this.launch(a.bundle_id) }))))))));
  },
  cleanup() { this.targets.destroy(); (this.offs || []).forEach((f) => f()); },
};
