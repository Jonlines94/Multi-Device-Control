import { api } from './api.js';
import { h, clear, toast, busy, confirmDialog } from './ui.js';
import { state, on, selectedDevices } from './state.js';
import { createRemote } from './remote.js';
import { createTargets } from './targets.js';

// NETFLIX PROVISIONING (experimental feasibility test).
// Same staged, human-confirmed flow as `atv_test.py netflix-test`; same JSON result file.
// There are NO username/password fields: this test only ever sends the text "DESTINY TEST".
const TEST_TEXT = 'DESTINY TEST';
const S = {};   // per-device progress, kept while you move between pages
const files = {};
const st = (id) => (S[id] ||= {});

export const netflixPage = {
  id: 'netflix', label: 'Netflix',
  render(root) {
    this.targets = createTargets({ title: 'Step 1 – select Apple TVs' });
    this.remote = createRemote({ getTargets: () => [...state.selection] });
    this.steps = h('div', { class: 'steps' });
    root.append(
      h('div', { class: 'page-head' }, h('div', null, h('h2', { class: 'page-title', text: 'Netflix provisioning' }),
        h('div', { class: 'page-note', text: 'Experimental – proves whether normal remote control + Companion text entry works. No Netflix login is attempted or stored.' }))),
      h('div', { class: 'net-layout' },
        h('div', null, this.targets.el, h('div', { style: { height: '14px' } }), this.steps),
        h('div', { class: 'panel sticky' }, h('h3', { class: 'section-title', text: 'Remote' }), this.remote.el)));
    this.renderSteps();
    this.offs = [on('selection', () => this.renderSteps()), on('devices', () => this.renderSteps())];
  },
  name: (d) => h('div', { class: 'dn', text: d.room_name }),

  renderSteps() {
    const devs = selectedDevices();
    const ids = devs.map((d) => d.id);
    const checked = devs.filter((d) => st(d.id).check);
    const installed = devs.filter((d) => st(d.id).check && st(d.id).check.installed);
    const focused = devs.filter((d) => st(d.id).focus === 'FOCUSED');
    const none = !devs.length;
    const cell = (label, val, cls) => h('div', { class: 'cell' }, h('small', { text: label }), h('span', { class: cls || '', text: val }));
    const yn = (v) => (v === true ? ['YES', 'v-yes'] : v === false ? ['NO', 'v-no'] : ['—', 'v-none']);

    // STEP 2
    const s2rows = devs.map((d) => {
      const c = st(d.id).check;
      if (!c) return h('div', { class: 'dev-row' }, this.name(d), h('span', { class: 'v-none', text: 'not checked' }));
      if (c.code && !c.installed && c.installed !== false) return h('div', { class: 'dev-row' }, this.name(d), h('span', { class: 'v-no', text: c.message }));
      const [t, k] = yn(c.installed);
      return h('div', { class: 'dev-row' }, this.name(d),
        cell('Netflix Installed', t, k), cell('Bundle ID', c.bundle_id || '—', 'mono'),
        cell('LaunchApp Support', c.launch_app_support || '—', c.launch_app_support === 'Available' ? 'v-yes' : 'v-warn'),
        cell('AppList Support', c.app_list_support || '—', c.app_list_support === 'Available' ? 'v-yes' : 'v-warn'),
        c.installed === false ? h('span', { class: 'v-no', text: 'Netflix not found' }) : null);
    });
    const checkBtn = h('button', { class: 'btn primary', type: 'button', text: 'Check Netflix', disabled: none, onclick: (e) => busy(e.currentTarget, () => this.check(ids)) });

    // STEP 3
    const launchBtn = h('button', { class: 'btn primary', type: 'button', text: 'Launch Netflix', disabled: !installed.length, onclick: (e) => busy(e.currentTarget, () => this.launch(installed.map((d) => d.id))) });
    const s3rows = installed.filter((d) => st(d.id).launch).map((d) => {
      const s = st(d.id);
      const confirm = s.launch.ok
        ? (s.launchConfirm === null || s.launchConfirm === undefined
          ? h('div', { class: 'actions' },
            h('button', { class: 'btn small primary', type: 'button', text: 'Yes – Netflix opened', onclick: () => this.confirmLaunch(d.id, true) }),
            h('button', { class: 'btn small danger', type: 'button', text: 'No – did not open', onclick: () => this.confirmLaunch(d.id, false) }))
          : h('span', { class: s.launchConfirm ? 'v-yes' : 'v-no', text: s.launchConfirm ? 'Confirmed: Netflix opened' : 'Reported: did not open' }))
        : h('span', { class: 'v-no', text: s.launch.message });
      return h('div', { class: 'dev-row' }, this.name(d), confirm);
    });
    const anyAccepted = installed.some((d) => st(d.id).launch && st(d.id).launch.ok);

    // STEP 4
    const kbBtn = h('button', { class: 'btn', type: 'button', text: 'Check text input', disabled: none, onclick: (e) => busy(e.currentTarget, () => this.keyboard(ids)) });
    const s4rows = devs.filter((d) => st(d.id).focus).map((d) => {
      const f = st(d.id).focus;
      return h('div', { class: 'dev-row' }, this.name(d),
        cell('Keyboard Focus', f, f === 'FOCUSED' ? 'v-yes' : f === 'Not focused' ? 'v-warn' : 'v-none'));
    });

    // STEP 5
    const sendBtn = h('button', { class: 'btn primary', type: 'button', text: 'Send test text', disabled: !focused.length, onclick: () => this.sendText(focused.map((d) => d.id)) });
    const s5rows = devs.filter((d) => st(d.id).text).map((d) => {
      const s = st(d.id);
      let right;
      if (!s.text.ok) right = h('span', { class: 'v-no', text: s.text.message });
      else if (s.textConfirm === null || s.textConfirm === undefined) {
        right = h('div', { class: 'actions' }, h('span', { class: 'confirm-q', text: `Did "${TEST_TEXT}" appear on the Apple TV?` }),
          h('button', { class: 'btn small primary', type: 'button', text: 'Yes', onclick: () => this.confirmText(d.id, true) }),
          h('button', { class: 'btn small danger', type: 'button', text: 'NO', onclick: () => this.confirmText(d.id, false) }));
      } else right = h('span', { class: s.textConfirm ? 'v-yes' : 'v-no', text: s.textConfirm ? `CONFIRMED: "${TEST_TEXT}" APPEARED` : 'Reported: text did not appear' });
      return h('div', { class: 'dev-row' }, this.name(d), right);
    });

    const fileLines = devs.filter((d) => files[d.id]).map((d) => h('div', { class: 'file-note', text: `${d.room_name}: result saved to ${files[d.id]}` }));

    const step = (n, title, done, locked, ...body) => h('section', { class: `step${done ? ' done' : ''}${locked ? ' locked' : ''}` },
      h('div', { class: 'step-head' }, h('span', { class: 'step-no', text: done ? '✓' : String(n) }), h('span', { class: 'step-title', text: title })),
      h('div', { class: 'step-body' }, body));

    clear(this.steps).append(
      step(2, 'Check Netflix', checked.length > 0, none,
        h('p', { text: 'Is Netflix installed, and does pyatv report LaunchApp and AppList support?' }), checkBtn, s2rows),
      step(3, 'Launch Netflix', devs.some((d) => st(d.id).launchConfirm === true), !installed.length,
        h('p', { text: 'Launch the app by its exact bundle ID. pyatv returning without an error does not prove Netflix opened – you confirm it on the TV.' }),
        launchBtn,
        anyAccepted ? h('div', { class: 'notice info', style: { marginTop: '12px', whiteSpace: 'pre-line' }, text: 'Launch command accepted.\n\nPlease visually confirm Netflix opened.' }) : null, s3rows),
      step(4, 'Check text input', devs.some((d) => st(d.id).focus === 'FOCUSED'), none,
        h('p', { text: 'Navigate Netflix to Search using the remote. When the on-screen keyboard appears, press Check text input. Do not enter any credentials.' }), kbBtn, s4rows),
      step(5, 'Send test text', devs.some((d) => st(d.id).textConfirm === true), !focused.length,
        h('p', { text: `Sends only the harmless test text "${TEST_TEXT}" (keyboard.text_set) to Apple TVs whose keyboard is FOCUSED.` }), sendBtn, s5rows),
      fileLines.length ? h('div', { class: 'panel' }, h('h3', { class: 'section-title', text: 'Diagnostic result files' }), fileLines) : null);
  },

  async check(ids) {
    if (!ids.length) return;
    try {
      const data = await api.post('/netflix/check', { device_ids: ids });
      data.results.forEach((r) => {
        const s = st(r.device_id);
        s.check = r; s.launch = null; s.launchConfirm = null; s.focus = null; s.text = null; s.textConfirm = null;
        if (r.result_file) files[r.device_id] = r.result_file;
      });
      toast('Check complete', 'ok');
    } catch (e) { toast(e.message, 'error'); }
    this.renderSteps();
  },
  async launch(ids) {
    if (!ids.length) return;
    try {
      const data = await api.post('/netflix/launch', { device_ids: ids });
      data.results.forEach((r) => { const s = st(r.device_id); s.launch = r; s.launchConfirm = null; });
    } catch (e) { toast(e.message, 'error'); }
    this.renderSteps();
  },
  async confirmLaunch(id, opened) {
    try { const r = await api.post('/netflix/confirm-launch', { device_id: id, confirmed: opened }); st(id).launchConfirm = opened; files[id] = r.result_file; }
    catch (e) { toast(e.message, 'error'); }
    this.renderSteps();
  },
  async keyboard(ids) {
    if (!ids.length) return;
    try {
      const data = await api.post('/netflix/keyboard-check', { device_ids: ids });
      data.results.forEach((r) => { st(r.device_id).focus = r.focus || 'UNKNOWN'; });
    } catch (e) { toast(e.message, 'error'); }
    this.renderSteps();
  },
  async sendText(ids) {
    const yes = await confirmDialog({ title: 'Send test text', message: `This will send to ${ids.length} Apple TV${ids.length > 1 ? 's' : ''}:`, detail: TEST_TEXT, confirmLabel: 'Send' });
    if (!yes) return;
    try {
      const data = await api.post('/netflix/send-test-text', { device_ids: ids, confirm_text: TEST_TEXT });
      data.results.forEach((r) => { const s = st(r.device_id); s.text = r; s.textConfirm = null; });
    } catch (e) { toast(e.message, 'error'); }
    this.renderSteps();
  },
  async confirmText(id, appeared) {
    try { const r = await api.post('/netflix/confirm-text', { device_id: id, confirmed: appeared }); st(id).textConfirm = appeared; files[id] = r.result_file; }
    catch (e) { toast(e.message, 'error'); }
    this.renderSteps();
  },
  cleanup() { this.targets.destroy(); this.remote.destroy(); (this.offs || []).forEach((f) => f()); },
};
