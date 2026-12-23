import { api } from './api.js';
import { h, clear, toast, busy, platformName } from './ui.js';
import { icon } from './icons.js';
import { state, on, setSelection, toggleSelection, replaceDevices, loadStatus, loadLocations, loadTags, loadViews, flatLocations } from './state.js';
import { healthCell, healthOf, tagChips, simBadge, HEALTH } from './fm.js';
import { openSavedViews } from './views.js';
import { openNetworkInventory } from './netinv.js';
import { shell, cmdButton } from './shell.js';
import { openDrawer, closeDrawer, drawerDeviceId } from './drawer.js';
import { openAddDevice } from './adddevice.js';
import { bulkBar } from './bulk.js';
import { pairState, needsPairing, pairDevice } from './pairstate.js';
import { openPairQueue } from './pairqueue.js';

// DEVICES: a compact table. Click a row for the detail drawer; tick rows to act on several.
const COLS = [
  ['name', 'Device', (d) => d.room_name.toLowerCase()],
  ['platform', 'Platform', (d) => d.provider || 'APPLE_TV'],
  ['location', 'Location', (d) => (d.location_path || '~').toLowerCase()],
  ['groups', 'Groups', (d) => (d.groups || []).map((g) => g.name).join(' ').toLowerCase(), 'hide-sm'],
  ['tags', 'Tags', (d) => (d.tags || []).map((t) => t.name).join(' ').toLowerCase(), 'hide-md'],
  ['ip', 'Address', (d) => d.ip.split('.').map((p) => p.padStart(3, '0')).join('.')],
  ['status', 'State', (d) => ({ online: 0, unknown: 1, offline: 2 }[d.status] ?? 1)],
  ['pairing', 'Pairing', (d) => ({ PAIRED: 2, UNKNOWN: 1, BUSY: 1 }[pairState(d).key] ?? 0)],
  ['health', 'Health', (d) => ['CRITICAL', 'WARNING', 'UNKNOWN', 'MAINTENANCE', 'HEALTHY'].indexOf(healthOf(d))],
  ['seen', 'Last seen', (d) => d.last_seen || '', 'hide-md'],
];
const sort = { key: 'name', dir: 1 };
const FKEYS = ['platform', 'group', 'state', 'pairing', 'location', 'tag', 'health', 'maintenance'];
const filt = { platform: 'all', group: 'all', state: 'all', pairing: 'all', location: 'all', tag: 'all', health: 'all', maintenance: 'all' };
const filtersActive = () => FKEYS.filter((k) => filt[k] !== 'all').length + (shell.query.trim() ? 1 : 0);
const PAGE = 120;                 // rows drawn at once; "Show more" adds another page (keeps 250+ devices responsive)
let limit = PAGE;
let showRetired = false;
let defaultApplied = false;

// saved views <-> the filter object (a view stores filters only - never selections or devices)
export function filtersToView() {
  const v = { search: shell.query.trim(), provider: filt.platform, status: filt.state, health: filt.health, location_id: filt.location, group_id: filt.group, tag_id: filt.tag, maintenance: filt.maintenance === 'all' ? '' : filt.maintenance, sort: `${sort.key}:${sort.dir}` };
  Object.keys(v).forEach((k) => { if (v[k] === 'all' || v[k] === '') delete v[k]; });
  return v;
}
export function applyView(f) {
  Object.assign(filt, { platform: f.provider || 'all', state: f.status || 'all', health: f.health || 'all', location: f.location_id ? String(f.location_id) : 'all', group: f.group_id ? String(f.group_id) : 'all', tag: f.tag_id ? String(f.tag_id) : 'all', maintenance: f.maintenance || 'all', pairing: 'all' });
  if (f.sort) { const [k, d] = String(f.sort).split(':'); if (COLS.some((c) => c[0] === k)) { sort.key = k; sort.dir = d === '-1' ? -1 : 1; } }
  const q = f.search || '';
  const i = document.getElementById('cmd-search-input'); if (i) i.value = q;
  shell.setQuery(q);
  limit = PAGE;
}

const filterSig = () => JSON.stringify([state.devices.length, state.devices.filter((d) => d.provider === 'ANDROID_TV').length, state.groups.map((g) => [g.id, g.name, g.member_count]), flatLocations().map((l) => [l.id, l.path]), state.tags.map((t) => [t.id, t.name]), state.views.map((v) => [v.id, v.name]), showRetired]);
const stateLabel = (s) => (s === 'online' ? 'Online' : s === 'offline' ? 'Offline' : 'Unknown');
const stateColor = (s) => (s === 'online' ? 'green' : s === 'offline' ? 'red' : 'grey');

function groupsCell(d) {
  const gs = d.groups || [];
  if (!gs.length) return h('span', { class: 'faint', text: '—' });
  const names = gs.map((g) => g.name);
  return h('span', { class: 'dim', title: names.join(', '), text: names.length > 2 ? `${names[0]} · ${names[1]} +${names.length - 2}` : names.join(' · ') });
}

const RET = (d) => d.lifecycle && d.lifecycle !== 'ACTIVE';
function buildRow(d) {
  const droid = d.provider === 'ANDROID_TV';
  const retired = RET(d);
  const paired = d.paired;
  const dot = h('span', { class: `dot ${stateColor(d.status)}` });
  const label = h('span', { text: stateLabel(d.status) });
  const state_ = h('span', { class: `state-cell status-line ${stateColor(d.status)}` }, dot, label);
  const pairCell = h('td', { class: 'pair-cell', onclick: (e) => { if (e.target.closest('button')) e.stopPropagation(); } });
  const seen = h('span', { class: 'dim', text: d.health ? d.health.seen_text.replace(/^Seen /, '') : 'UNKNOWN' });
  const hcell = retired ? h('span', { class: 'badge grey', text: d.lifecycle === 'REPLACED' ? 'Replaced' : 'Retired' }) : healthCell(d);
  const hwrap = h('td', null, hcell);
  const tr = h('tr', { dataset: { id: d.id }, tabindex: 0, 'aria-label': d.room_name, class: (retired ? 'retired ' : '') + (d.maintenance && d.maintenance.enabled ? 'maint' : '') },
    h('td', { class: 'sel', onclick: (e) => e.stopPropagation() },
      retired ? null : h('label', { class: 'check', title: 'Select for control' },
        h('input', { type: 'checkbox', checked: state.selection.has(d.id), 'aria-label': `Select ${d.room_name}`, onchange: (e) => toggleSelection(d.id, e.target.checked) }))),
    h('td', null, h('span', { class: 'cname', text: d.room_name }), simBadge(d), d.model && d.model !== platformName(d.provider) ? h('span', { class: 'csub', text: d.model }) : null),
    h('td', { class: 'dim', text: droid ? 'Google TV' : 'Apple TV' }),
    h('td', null, d.location_path ? h('span', { class: 'dim', title: d.location_path, text: d.location_path }) : h('span', { class: 'faint', text: 'Unassigned' })),
    h('td', { class: 'hide-sm' }, groupsCell(d)),
    h('td', { class: 'hide-md' }, tagChips(d.tags)),
    h('td', { class: 'addr', text: d.ip }),
    h('td', null, state_),
    pairCell,
    hwrap,
    h('td', { class: 'hide-md' }, seen));
  tr._dot = dot; tr._label = label; tr._state = state_; tr._pair = pairCell; tr._seen = seen;
  paintPair(tr, d);
  tr.addEventListener('click', () => { openDrawer(d.id, { onClose: () => fleetPage.markOpen() }); fleetPage.markOpen(); });
  // keyboard: arrows move between rows, Enter opens. Only while a row itself has focus (never while typing in a field).
  tr.addEventListener('keydown', (e) => {
    if (e.target !== tr) return;
    if (e.key === 'Enter') tr.click();
    else if (e.key === 'ArrowDown' && tr.nextElementSibling) { e.preventDefault(); tr.nextElementSibling.focus(); }
    else if (e.key === 'ArrowUp' && tr.previousElementSibling) { e.preventDefault(); tr.previousElementSibling.focus(); }
  });
  return tr;
}
// PAIRING column: a clear [Pair] button when pairing is needed, a plain status otherwise. Clicking it never opens the drawer.
function paintPair(tr, d) {
  const ps = pairState(d);
  const sig = `${ps.key}|${ps.label}`;
  if (tr._pairSig === sig) return;
  tr._pairSig = sig;
  const cell = tr._pair;
  clear(cell);
  if (RET(d)) { cell.append(h('span', { class: 'faint', text: '—' })); return; }
  if (ps.key === 'PAIRED') cell.append(h('span', { class: 'status-line green' }, h('span', { class: 'dot green' }), 'Paired'));
  else if (ps.key === 'UNKNOWN') cell.append(h('span', { class: 'faint', text: 'Unknown' }));
  else cell.append(ps.key === 'BUSY' ? h('span', { class: 'pair-fail', text: ps.label }) : null, ps.key === 'FAILED' ? h('span', { class: 'pair-fail', text: ps.label, title: ps.detail }) : null,
    h('button', { class: 'btn small primary pair-btn', type: 'button', text: 'Pair', title: ps.detail || 'Pair this device', onclick: (e) => { e.stopPropagation(); pairDevice(deviceNow(d.id) || d); } }));
}
const pairFilterKey = (d) => ({ PAIRED: 'paired', UNPAIRED: 'unpaired', FAILED: 'failed' }[pairState(d).key] || 'other');
const deviceNow = (id) => state.devices.find((x) => x.id === id);

// everything except live status, so a status change can be patched in place (the dot fades colour)
const staticSig = (d) => JSON.stringify([d.room_name, d.model, d.provider, (d.groups || []).map((g) => g.name), d.ip, d.location_path, (d.tags || []).map((t) => t.name), healthOf(d), d.lifecycle, d.simulated]);

export const fleetPage = {
  id: 'fleet', label: 'Devices',
  rows: new Map(),
  seen: null,
  render(root) {
    this.rows = new Map(); this.seen = null; this.retired = []; limit = PAGE;
    Promise.allSettled([loadLocations(), loadTags(), loadViews()]).then(() => {
      if (!defaultApplied) { defaultApplied = true; const dv = state.views.find((v) => v.is_default); if (dv) applyView(dv.filters); }
      // 0.29.0: a link can ask for one filter, e.g. #/devices?pairing=unpaired from the setup guide
      const q = new URLSearchParams((location.hash.split('?')[1] || ''));
      FKEYS.forEach((k) => { if (q.get(k)) filt[k] = q.get(k); });
      this.drawFilters(); this.update();
    });
    shell.setPage({ title: 'Devices', search: { placeholder: 'Search devices…', onInput: () => this.afterFilter() },
      actions: [cmdButton({ label: 'Find TVs', icon: 'discovery', onclick: () => { location.hash = '#/setup'; } }),
        cmdButton({ label: 'Add device', icon: 'plus', primary: true, onclick: () => openAddDevice() })] });
    this.filters = h('div', { class: 'toolbar' });
    this.selbar = h('div');
    this.tbody = h('tbody');
    this.head = h('tr');
    this.table = h('table', { class: 'grid' }, h('thead', null, this.head), this.tbody);
    this.tableWrap = h('div', { class: 'grid-wrap' }, this.table);
    this.empty = h('div');
    this.more = h('div');
    root.append(this.filters, this.selbar, this.tableWrap, this.more, this.empty);
    this.drawFilters(); this.drawHead(); this.update();
    this.offs = [on('devices', () => this.update()), on('selection', () => this.update(true)), on('groups', () => { this.drawFilters(); this.update(); }), on('locations', () => this.drawFilters()), on('tags', () => this.drawFilters()), on('views', () => this.drawFilters())];
  },
  drawHead() {
    clear(this.head);
    const all = h('input', { type: 'checkbox', 'aria-label': 'Select all shown', onchange: (e) => { const ids = this.visible().filter((d) => !RET(d)).map((d) => d.id); setSelection(e.target.checked ? [...new Set([...state.selection, ...ids])] : [...state.selection].filter((i) => !ids.includes(i))); } });
    this.allBox = all;
    this.head.append(h('th', { class: 'sel' }, h('label', { class: 'check' }, all)));
    COLS.forEach(([key, label, , hide]) => this.head.append(h('th', { class: 'sortable ' + (hide || ''), onclick: () => { if (sort.key === key) sort.dir *= -1; else { sort.key = key; sort.dir = 1; } this.drawHead(); this.update(); } },
      label, sort.key === key ? h('span', { class: 'arrow', text: sort.dir > 0 ? '▴' : '▾' }) : null)));
  },
  drawFilters() {
    clear(this.filters);
    const ds = state.devices;
    const cnt = (p) => ds.filter((d) => (d.provider || 'APPLE_TV') === p).length;
    this.filterSig = filterSig();
    const seg = h('div', { class: 'seg', role: 'group', 'aria-label': 'Platform' },
      [['all', 'All', ds.length], ['APPLE_TV', 'Apple TV', cnt('APPLE_TV')], ['ANDROID_TV', 'Google TV', cnt('ANDROID_TV')]].map(([k, l, n]) =>
        h('button', { class: 'seg-btn' + (filt.platform === k ? ' on' : ''), type: 'button', onclick: () => { filt.platform = k; this.drawFilters(); this.update(); } }, l, h('span', { class: 'n', text: String(n) }))));
    this.filters.append(seg);
    const pick = (key, label, options) => {
      const sel = h('select', { class: 'fsel' + (filt[key] !== 'all' ? ' active' : ''), 'aria-label': label, title: label,
        onchange: (e) => { filt[key] = e.target.value; e.target.classList.toggle('active', filt[key] !== 'all'); this.afterFilter(); } },
        options.map(([v, l]) => h('option', { value: v, text: l })));
      sel.value = filt[key];
      return sel;
    };
    if (state.groups.length) {
      if (!state.groups.some((g) => String(g.id) === filt.group)) filt.group = 'all';
      this.filters.append(pick('group', 'Group', [['all', 'Any group'], ...state.groups.map((g) => [String(g.id), `${g.name} (${g.member_count})`])]));
    }
    const locs = flatLocations();
    if (locs.length) {
      if (filt.location !== 'all' && !locs.some((l) => String(l.id) === filt.location)) filt.location = 'all';
      this.filters.append(pick('location', 'Location', [['all', 'Any location'], ['none', 'Unassigned'], ...locs.map((l) => [String(l.id), `${' '.repeat(l.depth)}${l.name}`])]));
    }
    if (state.tags.length) {
      if (filt.tag !== 'all' && !state.tags.some((t) => String(t.id) === filt.tag)) filt.tag = 'all';
      this.filters.append(pick('tag', 'Tag', [['all', 'Any tag'], ...state.tags.map((t) => [String(t.id), t.name])]));
    }
    this.filters.append(
      pick('state', 'Connection state', [['all', 'Any state'], ['online', 'Online'], ['offline', 'Offline'], ['unknown', 'Unknown']]),
      pick('health', 'Health', [['all', 'Any health'], ...Object.entries(HEALTH).map(([k, v]) => [k, v[0]])]),
      pick('pairing', 'Pairing', [['all', 'Any pairing'], ['paired', 'Paired'], ['unpaired', 'Not paired'], ['failed', 'Pairing failed']]),
      pick('maintenance', 'Maintenance', [['all', 'Any maintenance'], ['on', 'In maintenance'], ['off', 'Not in maintenance']]));
    this.clearBtn = h('button', { class: 'btn small quiet', type: 'button', title: 'Clear search and filters', onclick: () => this.clearFilters() }, icon('close', 12), 'Clear filters');
    this.clearBtn.hidden = !filtersActive();
    this.filters.append(this.clearBtn,
      h('button', { class: 'btn small quiet', type: 'button', title: 'Saved views: filters only', onclick: () => openSavedViews({ current: filtersToView, apply: (f) => { applyView(f); this.drawFilters(); this.update(); } }) }, 'Views', h('span', { class: 'n faint', text: state.views.length ? ` ${state.views.length}` : '' })),
      h('label', { class: 'check', style: { fontSize: '12px', color: 'var(--dim)', gap: '6px' }, title: 'Replaced and retired devices are hidden by default; their history is kept' },
        h('input', { type: 'checkbox', checked: showRetired, onchange: async (e) => { showRetired = e.target.checked; await this.loadRetired(); this.drawFilters(); this.update(); } }), 'Show retired / replaced devices'),
      h('span', { class: 'spacer' }),
      h('button', { class: 'btn small quiet', type: 'button', title: 'IP, MAC, hostname, subnet and how each device was found', onclick: openNetworkInventory }, 'Network inventory'),
      h('button', { class: 'btn small quiet', type: 'button', title: 'Re-check every device now', onclick: async (e) => {
        await busy(e.currentTarget, async () => {
          try { const d = await api.post('/devices/refresh'); replaceDevices(d.devices); loadStatus(); toast('Fleet refreshed', 'ok'); } catch (err) { toast(err.message, 'error'); }
        });
      } }, icon('refresh', 13), 'Refresh now'));
  },
  async loadRetired() {
    this.retired = [];
    if (!showRetired) return;
    try { this.retired = (await api.get('/devices?include_retired=true')).devices.filter(RET); } catch (e) { toast(e.message, 'error'); }
  },
  afterFilter() { limit = PAGE; if (this.clearBtn) this.clearBtn.hidden = !filtersActive(); this.update(); },
  clearFilters() {
    Object.assign(filt, { platform: 'all', group: 'all', state: 'all', pairing: 'all', location: 'all', tag: 'all', health: 'all', maintenance: 'all' }); limit = PAGE;
    const i = document.getElementById('cmd-search-input'); if (i) i.value = '';
    shell.clearQuery();
    this.drawFilters(); this.update();
  },
  visible() {
    const q = shell.query.trim().toLowerCase();
    const col = COLS.find((c) => c[0] === sort.key);
    const loc = filt.location !== 'all' && filt.location !== 'none' ? flatLocations().find((l) => String(l.id) === filt.location) : null;
    const inLoc = (d) => filt.location === 'all' || (filt.location === 'none' ? !d.location_id : !!loc && !!d.location_path && (d.location_path === loc.path || d.location_path.startsWith(`${loc.path} / `)));
    const list = showRetired ? [...state.devices, ...(this.retired || [])] : state.devices;
    return list.filter((d) => inLoc(d) &&
      (filt.tag === 'all' || (d.tags || []).some((t) => String(t.id) === filt.tag)) &&
      (filt.health === 'all' || healthOf(d) === filt.health) &&
      (filt.maintenance === 'all' || (filt.maintenance === 'on') === !!(d.maintenance && d.maintenance.enabled)) &&
      (filt.platform === 'all' || (d.provider || 'APPLE_TV') === filt.platform) &&
      (filt.group === 'all' || (d.group_ids || []).includes(Number(filt.group))) &&
      (filt.state === 'all' || (['online', 'offline'].includes(d.status) ? d.status : 'unknown') === filt.state) &&
      (filt.pairing === 'all' || pairFilterKey(d) === filt.pairing) &&
      (!q || [d.room_name, d.name, d.ip, d.model, d.serial, d.mac, d.location_path, ...(d.tags || []).map((t) => t.name), ...(d.groups || []).map((g) => g.name)].some((v) => (v || '').toLowerCase().includes(q))))
      .sort((a, b) => { const x = col[2](a), y = col[2](b); return (x < y ? -1 : x > y ? 1 : a.room_name.localeCompare(b.room_name, undefined, { numeric: true })) * sort.dir; });
  },
  markOpen() {
    const open = drawerDeviceId();
    this.tbody.querySelectorAll('tr').forEach((tr) => tr.classList.toggle('open', Number(tr.dataset.id) === open));
  },
  update(selectionOnly = false) {
    const all = this.visible();
    const shown = all.slice(0, limit);
    const total = state.devices.length;
    shell.setMeta(all.length === total ? `${total} device${total === 1 ? '' : 's'}` : `${all.length} of ${total} devices`);
    if (!selectionOnly && this.filterSig !== filterSig()) this.drawFilters();   // not on every poll: an open dropdown must stay open
    if (this.clearBtn) this.clearBtn.hidden = !filtersActive();
    // rows: reuse elements, patch live status in place, rebuild only when something static changed
    const first = this.seen === null;
    const ids = new Set(state.devices.map((d) => d.id));
    for (const id of [...this.rows.keys()]) if (!ids.has(id)) this.rows.delete(id);
    const frag = [];
    shown.forEach((d) => {
      const sig = staticSig(d);
      let rec = this.rows.get(d.id);
      if (!rec || rec.sig !== sig) {
        const el = buildRow(d);
        if (!first && this.seen && !this.seen.has(d.id)) el.classList.add('enter');
        rec = { sig, el, status: d.status, paired: d.paired };
        this.rows.set(d.id, rec);
      } else {
        if (rec.status !== d.status) {
          rec.el._dot.className = `dot ${stateColor(d.status)}`; rec.el._state.className = `state-cell status-line ${stateColor(d.status)}`; rec.el._label.textContent = stateLabel(d.status);
          rec.status = d.status;
        }
        paintPair(rec.el, d);
        if (d.health) rec.el._seen.textContent = d.health.seen_text.replace(/^Seen /, '');
      }
      const cb = rec.el.querySelector('input[type=checkbox]');
      if (cb) cb.checked = state.selection.has(d.id);
      rec.el.classList.toggle('selected', state.selection.has(d.id));
      frag.push(rec.el);
    });
    this.tbody.replaceChildren(...frag);
    this.seen = new Set(state.devices.map((d) => d.id));
    clear(this.more);
    if (all.length > shown.length) this.more.append(h('div', { class: 'more-row', style: { padding: '10px 0', textAlign: 'center' } },
      h('button', { class: 'btn small', type: 'button', text: `Show more (${all.length - shown.length} remaining)`, onclick: () => { limit += PAGE; this.update(); } })));
    this.markOpen();
    if (this.allBox) { const sel = shown.filter((d) => !RET(d)); const n = sel.filter((d) => state.selection.has(d.id)).length; this.allBox.checked = !!sel.length && n === sel.length; this.allBox.indeterminate = n > 0 && n < sel.length; }
    this.tableWrap.classList.toggle('hidden', !shown.length);
    // contextual bar: appears when something is ticked
    clear(this.selbar);
    if (state.selection.size) {
      const need = all.filter((d) => !RET(d) && state.selection.has(d.id) && needsPairing(d));
      if (need.length > 1) this.selbar.append(h('div', { class: 'pairq-bar' }, h('span', { text: `${need.length} devices require pairing` }),
        h('button', { class: 'btn small primary', type: 'button', text: 'Open pairing queue', onclick: () => openPairQueue(need.map((d) => d.id)) })));
      this.selbar.append(bulkBar(all.filter((d) => !RET(d)).map((d) => d.id)));
    }
    clear(this.empty);
    if (!shown.length) {
      this.empty.append(!total
        ? h('div', { class: 'empty' }, h('h3', { text: 'No TVs yet' }), h('p', { text: 'Find the Apple TVs and Google TVs on your network and choose which ones to manage.' }),
          h('a', { class: 'btn primary', href: '#/setup', text: 'Find TVs', style: { textDecoration: 'none' } }))
        : h('div', { class: 'empty' }, h('h3', { text: 'No devices match' }), h('p', { text: 'Clear the search or the filters to see the rest of the fleet.' })));
    }
  },
  cleanup() { (this.offs || []).forEach((f) => f()); closeDrawer(); },
};
