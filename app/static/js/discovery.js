import { api } from './api.js';
import { h, clear, toast, busy, kv, ladder, methodLabel, platformBadge, tc } from './ui.js';
import { icon } from './icons.js';
import { state, loadDevices } from './state.js';
import { shell } from './shell.js';
import { createGroupPicker } from './groups.js';
import { createFinder, addCandidates, candidateStatus, sourceChips } from './onboard.js';
import { openPairModal } from './pairing.js';
import { pairDevice } from './pairstate.js';
import { openDrawer } from './drawer.js';
import { createDiagnosticsSection, createRecordsPanel } from './discdiag.js';
import { openAddDevice } from './adddevice.js';

const ipKey = (ip) => ip.split('.').map((p) => p.padStart(3, '0')).join('.');

// DISCOVERY: find more devices (Apple TV and Google TV) after setup. Same finder as the wizard.
// Results arrive live in the table below the scan panel. The default list shows only NEW devices;
// devices already in the managed fleet are counted and can be revealed.
export const discoveryPage = {
  id: 'discovery', label: 'Discovery',
  render(root) {
    shell.setPage({ title: 'Discovery', actions: [h('a', { class: 'btn quiet', href: '#/setup', text: 'Setup wizard' })] });
    this.picked = new Set();
    this.rows = new Map();
    this.seenKeys = null;
    this.tbody = h('tbody');
    this.table = h('table', { class: 'grid' }, h('thead', null, h('tr', null,
      h('th', { class: 'sel' }, h('label', { class: 'check' }, this.allBox = h('input', { type: 'checkbox', 'aria-label': 'Select all new devices', onchange: (e) => {
        const ids = this.addable().map((c) => c.ip); this.picked = new Set(e.target.checked ? ids : []); this.renderList(); } }))),
      ['Device', 'Platform', 'Address', 'Model', 'Status', 'Found by', ''].map((t) => h('th', { text: t })))), this.tbody);
    this.empty = h('div');
    this.actions = h('div', { class: 'add-bar' });
    this.picker = createGroupPicker({ selected: [], compact: true });
    this.finder = createFinder({ inline: false, onChange: () => this.renderList(), onJob: (j, sc) => this.onJob(j, sc) });
    const addManually = (ip) => openAddDevice({ ip, onAdded: () => loadDevices() });
    // SHOW UNKNOWN CANDIDATES: hosts that look like they might be streaming devices but were not identified.
    // Engineering view; nothing here is ever added automatically.
    this.unknownBtn = h('button', { class: 'btn small quiet', type: 'button', text: 'Show unknown candidates', 'aria-expanded': 'false', onclick: () => this.toggleUnknown() });
    this.unknownRecs = createRecordsPanel({ onAdd: addManually }); this.unknownRecs.setView('unknown');
    this.unknownBox = h('div', { class: 'panel flat hidden' },
      h('div', { class: 'page-note', text: 'Hosts with a streaming-device port open that could not be identified as an Apple TV or Google TV. Test IP shows why. Nothing is added automatically.' }),
      this.unknownRecs.el);
    this.diag = createDiagnosticsSection({ onAdd: addManually });
    const p = this.finder.parts;
    this.methods = h('details', { class: 'method advanced', style: { marginTop: '20px' } }, h('summary', { text: 'Discovery methods and diagnostics' }), this.methodsBody = h('div'));
    root.append(p.findBox, p.status, p.offerBox, p.diagBox, this.finder.rv.el, h('div', { class: 'toolbar' }, this.unknownBtn), this.unknownBox, this.table, this.empty, this.actions,
      h('details', { class: 'method advanced', style: { marginTop: '20px' } }, h('summary', { text: 'Add by address, scan a range, saved networks' }), p.directBox),
      this.methods, this.diag.el);
    this.renderList();
    this.loadMethods();
    if (state.pendingScan) {   // Scan now pressed on Settings -> run it here
      const n = state.pendingScan; state.pendingScan = null;
      this.finder.runJob('/find', { network_ids: [n.id] }, 'selected').then(() => this.loadMethods());
    }
  },
  onJob(j, sc) {
    const n = sc ? sc.unknown_total : 0;
    if (this.unknownBtn) {
      const open = !this.unknownBox.classList.contains('hidden');
      this.unknownBtn.textContent = `${open ? 'Hide' : 'Show'} unknown candidates${n ? ` (${n})` : ''}`;
      if (j.state !== 'running' && open) this.unknownRecs.load();
    }
  },
  toggleUnknown() {
    const open = this.unknownBox.classList.toggle('hidden') === false;
    this.unknownBtn.setAttribute('aria-expanded', String(open));
    const sc = this.finder.getScan();
    const n = sc ? sc.unknown_total : 0;
    this.unknownBtn.textContent = `${open ? 'Hide' : 'Show'} unknown candidates${n ? ` (${n})` : ''}`;
    if (open) this.unknownRecs.load();
  },
  addable() { return this.finder.rv.visible().filter((c) => !c.managed); },
  async loadMethods(firewall = false) {
    let d;
    const box = this.methodsBody;
    try { d = await api.get(`/discovery/status${firewall ? '?firewall=1' : ''}`); } catch (e) { clear(box); box.append(h('div', { class: 'faint', text: e.message })); return; }
    const lf = d.last_find;
    const bg = h('input', { type: 'checkbox', checked: d.background.enabled, 'aria-label': 'Background device discovery', onchange: async (e) => {
      try { await api.put('/settings', { background_discovery: e.target.checked }); toast('Saved', 'ok'); this.loadMethods(); } catch (err) { toast(err.message, 'error'); }
    } });
    clear(box);
    box.append(
      h('h3', { class: 'section-title', text: 'Discovery methods', style: { marginTop: '8px' } }),
      ...d.methods.map((m) => h('div', { class: 'dm-row' }, h('span', { class: 'dm-label', text: m.label }),
        h('span', { class: `badge ${m.ok ? 'green' : 'amber'}`, text: m.value }), h('span', { class: 'faint', text: m.detail || '' }))),
      h('div', { class: 'opt' }, h('div', { class: 'opt-label' }, 'Background device discovery',
        h('small', { text: 'Lightweight: refreshes known devices and listens for Bonjour every few minutes. It never sweeps networks.' + (d.background.new_devices ? ` ${d.background.new_devices} new device(s) seen – run Find devices to review.` : '') })),
        h('label', { class: 'check' }, bg)),
      h('details', { class: 'method advanced' }, h('summary', { text: 'Advanced diagnostics' }),
        lf ? h('div', { style: { margin: '10px 0' } },
          kv('mDNS found', String(lf.mdns_found)), kv('Network scan found', String(lf.network_scan_found)), kv('Cached devices found', String(lf.cached_found)),
          h('div', { class: 'faint', text: `Last find: ${lf.state}, ${lf.seconds}s, ${lf.total} device(s)` }))
          : h('div', { class: 'faint', style: { margin: '10px 0' }, text: 'No search has run yet in this session.' }),
        h('div', { class: 'toolbar' },
          h('button', { class: 'btn small', type: 'button', text: 'Check Windows firewall', onclick: (e) => busy(e.currentTarget, () => this.loadMethods(true)) }),
          h('button', { class: 'btn small', type: 'button', text: 'Run discovery test', onclick: (e) => busy(e.currentTarget, () => this.runTest()) })),
        d.firewall ? this.firewallView(d.firewall) : null,
        this.testBox = h('div', { class: 'dtest' })));
  },
  firewallView(f) {
    return h('div', { class: `notice ${f.status === 'likely_blocking' ? 'warn' : 'info'}`, style: { marginTop: '10px' } },
      h('div', { text: f.summary }),
      f.suggested_rule ? h('div', { style: { marginTop: '8px' } }, h('div', { class: 'faint', text: 'Nothing is changed automatically. If Bonjour is blocked, the narrowest fix is one allow rule (run as administrator):' }),
        h('pre', { class: 'code', text: f.suggested_rule })) : null);
  },
  async runTest() {
    clear(this.testBox);
    let start;
    try { start = await api.post('/discovery/test'); } catch (e) { toast(e.message, 'error'); return; }
    const id = start.job.id;
    for (;;) {
      await new Promise((r) => setTimeout(r, 500));
      let j;
      try { j = (await api.get(`/scan/${id}`)).job; } catch (e) { toast(e.message, 'error'); return; }
      if (!this.testBox || !this.testBox.isConnected) return;
      clear(this.testBox);
      (j.stats.rows || []).forEach((r) => this.testBox.append(h('div', { class: 'dtest-row' },
        h('span', { class: 'dm-label mono', text: r.label }),
        h('span', { text: r.key === 'known' ? `${r.devices}/${r.total} reachable` : `${r.devices} device${r.devices === 1 ? '' : 's'}` }),
        h('span', { class: 'mono faint', text: `${r.seconds.toFixed(1)} seconds` }),
        r.note ? h('span', { class: 'faint', text: r.note }) : null)));
      if (j.state === 'running') this.testBox.append(h('div', { class: 'faint', text: `Testing: ${j.phase}…` }));
      else { if (j.stats.firewall) this.testBox.append(this.firewallView(j.stats.firewall)); return; }
    }
  },
  renderList() {
    const items = this.finder.rv.visible().sort((x, y) => ipKey(x.ip).localeCompare(ipKey(y.ip)));
    const addable = items.filter((c) => !c.managed);
    const first = this.seenKeys === null;
    const frag = [];
    items.forEach((c) => {
      const sig = JSON.stringify([c.managed, c.name, c.model, c.ready, c.state, c.companion_paired, c.paired, c.room_name, c.managed_paired, (c.sources || []).join()]);
      let rec = this.rows.get(c.ip);
      if (!rec || rec.sig !== sig) {
        const el = c.managed ? this.managedRow(c) : this.candRow(c);
        if (!first && !(this.seenKeys && this.seenKeys.has(c.ip))) el.classList.add('enter');
        rec = { sig, el }; this.rows.set(c.ip, rec);
      }
      const cb = rec.el.querySelector('input[type=checkbox]');
      if (cb) cb.checked = this.picked.has(c.ip);
      rec.el.classList.toggle('selected', this.picked.has(c.ip));
      frag.push(rec.el);
    });
    for (const k of [...this.rows.keys()]) if (!items.some((c) => c.ip === k)) this.rows.delete(k);
    this.tbody.replaceChildren(...frag);
    this.seenKeys = new Set([...(this.seenKeys || []), ...items.map((c) => c.ip)]);
    this.table.classList.toggle('hidden', !items.length);
    if (this.allBox) { const n = addable.filter((c) => this.picked.has(c.ip)).length; this.allBox.checked = !!addable.length && n === addable.length; this.allBox.indeterminate = n > 0 && n < addable.length; }
    clear(this.empty);
    if (!items.length) {
      this.empty.append(h('div', { class: 'faint', style: { padding: '14px 0' }, text: !this.finder.found.size
        ? 'Nothing found yet. Press Find devices, or use one of the direct methods below.'
        : 'No new devices. Everything that was found is already managed – use Show managed devices to see it.' }));
    }
    clear(this.actions);
    if (addable.length) {
      this.actions.append(
        h('span', { class: 'sel-count' }, h('b', { text: String(this.picked.size) }), ` of ${addable.length} selected`),
        h('span', { class: 'spacer' }),
        h('span', { class: 'faint', text: 'Add to groups' }), this.picker.el,
        h('button', { class: 'btn primary', type: 'button', disabled: !this.picked.size, onclick: (e) => busy(e.currentTarget, async () => {
          const chosen = addable.filter((c) => this.picked.has(c.ip));
          try {
            const r = await addCandidates(chosen, { groupIds: this.picker.getIds() });
            r.results.filter((x) => !x.ok).forEach((x) => toast(`${x.ip}: ${x.message}`, 'warn', 6000));
            if (r.added) toast(`${r.added} device${r.added === 1 ? '' : 's'} added`, 'ok');
            chosen.forEach((c) => { const ok = r.results.find((x) => x.ip === c.ip && x.ok); if (ok) { c.managed = c.in_fleet = true; c.device_id = ok.device.id; this.picked.delete(c.ip); } });
            this.finder.rv.redraw();
            this.renderList();
          } catch (err) { toast(err.message, 'error'); }
        }) }, icon('plus', 14), 'Add selected'));
    }
  },
  candRow(c) {
    const [color, label] = candidateStatus(c);
    const droid = c.provider === 'ANDROID_TV';
    const canPair = droid ? !!(c.identifier || c.identity_pending) : !!(c.companion_available || (c.companion_candidates || []).length || c.identifier);   // 0.17.2: pairing searches for the port itself
    return h('tr', { dataset: { ip: c.ip }, title: (c.notes || []).join(' ') },
      h('td', { class: 'sel' }, h('label', { class: 'check' }, h('input', { type: 'checkbox', 'aria-label': `Select ${c.name || c.ip}`,
        onchange: (e) => { if (e.target.checked) this.picked.add(c.ip); else this.picked.delete(c.ip); this.renderList(); } }))),
      h('td', null, h('span', { class: 'cname', text: c.name || c.ip }),
        c.identity_pending ? h('span', { class: 'csub', text: `${c.confidence_label || 'Identified'} · identity is confirmed when paired` }) : null),
      h('td', { class: 'dim', text: droid ? 'Google TV / Android TV' : 'Apple TV' }),
      h('td', { class: 'addr', text: c.ip }),
      h('td', { class: 'dim', text: [c.model, c.tvos_version ? `${droid ? 'Android' : 'tvOS'} ${c.tvos_version}` : null].filter(Boolean).join(' · ') || '—' }),
      h('td', null, h('span', { class: `badge ${color}`, text: label })),
      h('td', null, (c.sources && c.sources.length) ? sourceChips(c) : h('span', { class: 'faint', text: methodLabel(c.method) })),
      h('td', { class: 'act' }, h('span', { class: 'row-actions' },
        canPair && !(c.paired || c.companion_paired) ? h('button', { class: 'btn small primary', type: 'button', text: 'Add & pair', onclick: (e) => busy(e.currentTarget, () => this.addOne(c, true)) }) : null,
        h('button', { class: 'btn small' + (canPair && !(c.paired || c.companion_paired) ? ' quiet' : ''), type: 'button', text: canPair && !(c.paired || c.companion_paired) ? 'Add only' : 'Add', onclick: (e) => busy(e.currentTarget, () => this.addOne(c, false)) }))));
  },
  // ADD & PAIR: add the device, then pair it with the same pairing dialog used everywhere. ADD ONLY keeps it unpaired on purpose.
  async addOne(c, pair) {
    let r;
    try { r = await addCandidates([c], { groupIds: this.picker.getIds() }); } catch (err) { toast(err.message, 'error'); return; }
    const hit = r.results.find((x) => x.ip === c.ip);
    if (!hit || !hit.ok) { toast(`${c.ip}: ${hit ? hit.message : 'not added'}`, 'warn', 6000); return; }
    c.managed = c.in_fleet = true; c.device_id = hit.device.id; this.picked.delete(c.ip);
    await loadDevices();
    this.finder.rv.redraw(); this.renderList();
    if (pair) pairDevice(state.devices.find((d) => d.id === hit.device.id) || hit.device, () => { this.finder.rv.redraw(); this.renderList(); });
    else toast('Added without pairing', 'ok');
  },
  // an already-managed device: name, IP, platform, Managed - and View device, never Add
  managedRow(c) {
    return h('tr', { class: 'dimrow', dataset: { ip: c.ip } },
      h('td', { class: 'sel' }),
      h('td', null, h('span', { class: 'cname', text: c.room_name || c.name || c.ip })),
      h('td', { class: 'dim', text: c.provider === 'ANDROID_TV' ? 'Google TV' : 'Apple TV' }),
      h('td', { class: 'addr' }, c.ip, c.ip_changed ? h('span', { class: 'csub', text: `fleet: ${c.managed_ip}` }) : null),
      h('td', { class: 'dim', text: c.model || '—' }),
      h('td', null, h('span', { class: 'badge green', text: 'Managed' })),
      h('td', { class: 'faint', text: c.managed_paired ? 'Paired' : 'Not paired' }),
      h('td', { class: 'act' }, h('button', { class: 'btn small quiet', type: 'button', text: 'View device', onclick: () => openDrawer(c.device_id) })));
  },
  onDevices() {},
  cleanup() { if (this.finder) this.finder.destroy(); },
};
