import { api } from './api.js';
import { h, clear, toast, busy, ladder, platformBadge } from './ui.js';
import { state, locations, loadDevices, loadStatus, loadBranding, deviceById } from './state.js';
import { createGroupPicker } from './groups.js';
import { createFinder, addCandidates, candidateStatus } from './onboard.js';
import { openPairModal } from './pairing.js';

// FIRST-RUN WIZARD: 1 WELCOME - 2 FIND DEVICES - 3 FOUND DEVICES - 4 PAIR - 5 ORGANISE - 6 READY
// No command line, no network knowledge. Every step can be repeated or skipped.
const STEPS = ['Welcome', 'Find devices', 'Found devices', 'Pair devices', 'Organise', 'Ready'];

export const wizardPage = {
  id: 'setup', label: 'Setup',
  step: 0,
  finder: null,
  picked: new Set(),     // ips ticked on page 3
  added: [],             // fleet ids added during this run

  render(root) {
    this.root = root;
    if (this.step === 0 && !this.started) { this.picked = new Set(); this.added = []; }
    this.draw();
  },

  go(n) { this.step = n; this.draw(); window.scrollTo(0, 0); },

  draw() {
    const root = this.root;
    clear(root);
    const dots = h('ol', { class: 'wiz-steps', 'aria-label': 'Setup progress' }, STEPS.map((s, i) =>
      h('li', { class: i === this.step ? 'cur' : i < this.step ? 'done' : '', 'aria-current': i === this.step ? 'step' : null },
        h('span', { class: 'wiz-n', text: i < this.step ? '✓' : String(i + 1) }), h('span', { class: 'wiz-t', text: s }))));
    const body = h('div', { class: 'wiz-body' });
    root.append(h('div', { class: 'wizard' }, dots, body));
    [this.page1, this.page2, this.page3, this.page4, this.page5, this.page6][this.step].call(this, body);
  },

  nav(back, next) {
    return h('div', { class: 'wiz-nav' }, back || h('span'), next);
  },
  backBtn(to) { return h('button', { class: 'btn quiet', type: 'button', text: 'Back', onclick: () => this.go(to) }); },

  // ---------------------------------------------------------------- 1 -------- //
  page1(body) {
    const site = h('input', { type: 'text', maxLength: 60, value: state.branding.site_name || '', placeholder: 'e.g. M/Y Example, Harbour Hotel, Smith Residence', 'aria-label': 'Property name' });
    body.append(
      h('h2', { class: 'wiz-title', text: `Welcome to ${state.branding.product_name}` }),
      h('p', { class: 'wiz-lead', text: 'This sets up control of every streaming device (Apple TV and Google / Android TV) in your property from one screen. It takes a few minutes and needs no technical knowledge.' }),
      h('ol', { class: 'wiz-list' },
        h('li', { text: 'Find your Apple TVs and Google / Android TVs on the network' }), h('li', { text: 'Choose which ones to manage' }),
        h('li', { text: 'Pair each one (a code appears on the TV)' }), h('li', { text: 'Name them by room, group and location' })),
      h('p', { class: 'faint', style: { marginTop: '10px' }, text: 'After that, the Overview walks you through screen view, the Screen Wall and your apps.' }),
      h('div', { class: 'field', style: { maxWidth: '460px', marginTop: '22px' } }, h('label', { text: 'Property name (optional – shown at the top of every page)' }), site),
      this.nav(h('button', { class: 'btn quiet', type: 'button', text: 'Skip setup', onclick: () => this.finish(false) }),
        h('button', { class: 'btn primary big', type: 'button', text: 'Get started', onclick: (e) => busy(e.currentTarget, async () => {
          this.started = true;
          const v = site.value.trim();
          if (v !== (state.branding.site_name || '')) {
            try { await api.put('/branding', { site_name: v }); await loadStatus(); await loadBranding(); } catch (err) { toast(err.message, 'error'); return; }
          }
          this.go(1);
        }) })));
    setTimeout(() => site.focus(), 30);
  },

  // ---------------------------------------------------------------- 2 -------- //
  page2(body) {
    const next = h('button', { class: 'btn primary', type: 'button', text: 'Next', disabled: true, onclick: () => this.go(2) });
    if (this.finder) this.finder.destroy();
    this.finder = createFinder({ onChange: (list) => { next.disabled = !list.length; } });
    body.append(
      h('h2', { class: 'wiz-title', text: 'Find devices' }),
      h('p', { class: 'wiz-lead', text: 'Pick whichever method suits your network. You can use more than one, and come back to this step any time.' }),
      this.finder.el, this.nav(this.backBtn(0), next));
    next.disabled = !this.finder.found.size;
  },

  // ---------------------------------------------------------------- 3 -------- //
  page3(body) {
    const all = [...(this.finder ? this.finder.found.values() : [])];
    const list = all.filter((c) => !c.managed);        // new devices only; already-managed ones are not offered again
    const hidden = all.length - list.length;
    if (!this.visited3) { this.picked = new Set(list.map((c) => c.ip)); this.visited3 = true; }
    const count = h('span', { class: 'sel-count' });
    const addBtn = h('button', { class: 'btn primary', type: 'button', text: 'Add selected', onclick: (e) => busy(e.currentTarget, async () => {
      const chosen = list.filter((c) => this.picked.has(c.ip));
      if (!chosen.length) { if (this.added.length) this.go(3); else toast('Tick at least one device', 'warn'); return; }
      try {
        const r = await addCandidates(chosen);
        r.results.forEach((x) => { if (x.ok) this.added.push(x.device.id); });
        r.results.filter((x) => !x.ok).forEach((x) => toast(`${x.ip}: ${x.message}`, 'warn', 6000));
        if (!this.added.length) { toast('Nothing was added', 'warn'); return; }
        this.visited3 = false;
        this.go(3);
      } catch (err) { toast(err.message, 'error'); }
    }) });
    const update = () => { count.textContent = `${this.picked.size} selected`; addBtn.disabled = !this.picked.size; };
    const tbody = h('tbody', null, list.map((c) => {
      const [color, label] = candidateStatus(c);
      return h('tr', null,
        h('td', null, h('input', { type: 'checkbox', checked: this.picked.has(c.ip), 'aria-label': `Select ${c.name || c.ip}`, onchange: (e) => { if (e.target.checked) this.picked.add(c.ip); else this.picked.delete(c.ip); update(); } })),
        h('td', { text: c.name || '—' }), h('td', null, platformBadge(c.provider)), h('td', { class: 'mono', text: c.ip }),
        h('td', null, h('span', { class: `badge ${color}`, text: label })));
    }));
    body.append(
      h('h2', { class: 'wiz-title', text: 'Found devices' }),
      h('p', { class: 'wiz-lead', text: 'Tick the devices to manage. “Needs pairing” is normal – that is the next step.' }),
      list.length ? h('div', { class: 'tbl-wrap' }, h('table', { class: 'tbl' },
        h('thead', null, h('tr', null, h('th', { text: '' }), h('th', { text: 'Name' }), h('th', { text: 'Type' }), h('th', { text: 'IP address' }), h('th', { text: 'Status' }))), tbody))
        : h('div', { class: 'empty' }, h('h3', { text: hidden ? 'No new devices' : 'No devices found yet' }), h('p', { text: hidden ? `${hidden} found device(s) are already managed.` : 'Go back and try another method.' })),
      h('div', { class: 'toolbar', style: { marginTop: '12px' } }, count, hidden ? h('span', { class: 'faint', text: `Already managed: ${hidden} hidden` }) : null),
      this.nav(this.backBtn(1), addBtn));
    update();
  },

  // ---------------------------------------------------------------- 4 -------- //
  page4(body) {
    const rows = h('div', { class: 'pair-list' });
    const draw = () => {
      clear(rows);
      this.added.map(deviceById).filter(Boolean).forEach((d) => {
        const needs = d.paired !== true && d.companion_paired !== true;
        rows.append(h('div', { class: 'pair-row' },
          h('div', null, h('div', { class: 'found-name' }, d.room_name, platformBadge(d.provider)), h('div', { class: 'mono faint', text: d.ip })),
          h('span', { class: `badge ${needs ? 'amber' : 'green'}`, text: needs ? 'Needs pairing' : 'PAIRED' }),
          h('button', { class: 'btn small' + (needs ? ' primary' : ' quiet'), type: 'button', text: needs ? 'PAIR' : 'RE-PAIR',
            onclick: () => openPairModal({ name: d.room_name, ip: d.ip, provider: d.provider, onPaired: async () => { await loadDevices(); draw(); } }) })));
      });
    };
    body.append(
      h('h2', { class: 'wiz-title', text: 'Pair devices' }),
      h('div', { class: 'notice info' }, 'Press PAIR next to a device. A code appears on that TV’s screen – type it here. Do this once per device; you can also pair later from the Devices page.'),
      rows, this.nav(this.backBtn(2), h('button', { class: 'btn primary', type: 'button', text: 'Next', onclick: () => this.go(4) })));
    loadDevices().then(draw);
    draw();
  },

  // ---------------------------------------------------------------- 5 -------- //
  page5(body) {
    const devs = this.added.map(deviceById).filter(Boolean);
    const dl = h('datalist', { id: 'wiz-locations' }, locations().map((l) => h('option', { value: l })));
    const fields = devs.map((d) => ({
      d,
      room: h('input', { type: 'text', value: d.room_name, maxLength: 80, 'aria-label': 'Room' }),
      picker: createGroupPicker({ selected: d.group_ids || [], compact: true }),
      loc: h('input', { type: 'text', value: d.location || '', maxLength: 40, list: 'wiz-locations', 'aria-label': 'Location' }),
      notes: h('input', { type: 'text', value: d.notes || '', maxLength: 1000, 'aria-label': 'Notes' }),
    }));
    const save = h('button', { class: 'btn primary', type: 'button', text: 'Continue', onclick: (e) => busy(e.currentTarget, async () => {
      try {
        for (const f of fields) {
          if (!f.room.value.trim()) { toast('Every device needs a room name', 'warn'); f.room.focus(); return; }
          await api.patch(`/devices/${f.d.id}`, { room_name: f.room.value.trim(), group_ids: f.picker.getIds(), location: f.loc.value.trim(), notes: f.notes.value });
        }
        await loadDevices(); await loadBranding();
        this.go(5);
      } catch (err) { toast(err.message, 'error'); }
    }) });
    body.append(
      h('h2', { class: 'wiz-title', text: 'Organise' }),
      h('p', { class: 'wiz-lead', text: 'Optional – give each device a room name and file it under any number of groups and a location. You can change all of this later.' }),
      devs.length ? h('div', { class: 'tbl-wrap' }, dl, h('table', { class: 'tbl org' },
        h('thead', null, h('tr', null, ['ROOM', 'GROUPS', 'LOCATION', 'NOTES', 'IP'].map((t) => h('th', { text: t })))),
        h('tbody', null, fields.map((f) => h('tr', null, h('td', null, f.room), h('td', null, f.picker.el), h('td', null, f.loc), h('td', null, f.notes),
          h('td', { class: 'mono faint', text: f.d.ip })))))) : h('div', { class: 'faint', text: 'No devices were added in this run.' }),
      this.nav(this.backBtn(3), save));
  },

  // ---------------------------------------------------------------- 6 -------- //
  page6(body) {
    const n = state.devices.length;
    body.append(
      h('h2', { class: 'wiz-title', text: 'Ready' }),
      h('div', { class: 'wiz-done' }, h('div', { class: 'wiz-count', text: String(n) }),
        h('div', { class: 'wiz-lead', text: `${n} TV${n === 1 ? '' : 's'} added.` })),
      h('p', { class: 'wiz-lead', style: { textAlign: 'center' }, text: 'Next: screen view, a Screen Wall and your apps. The Overview shows each step with a button - it ticks them off as you go.' }),
      h('p', { class: 'faint', style: { textAlign: 'center' }, text: 'Add more TVs at any time with Find TVs in the menu.' }),
      h('div', { class: 'wiz-nav', style: { justifyContent: 'center' } },
        h('button', { class: 'btn primary big', type: 'button', text: 'Continue setting up', onclick: (e) => busy(e.currentTarget, () => this.finish(true)) })));
  },

  async finish() {
    try { await api.post('/setup', { complete: true }); await loadStatus(); } catch (e) { toast(e.message, 'error'); return; }
    try { await api.put('/setup-guide/hidden', { hidden: false }); } catch { /* the guide still shows by default */ }
    this.started = false; this.visited3 = false;
    if (this.finder) { this.finder.destroy(); this.finder = null; }
    location.hash = '#/dashboard';
  },

  cleanup() { if (this.finder && this.step !== 1) { /* keep results while moving between steps */ } },
};
