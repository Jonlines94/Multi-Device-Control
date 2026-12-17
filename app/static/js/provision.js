import { api } from './api.js';
import { h, clear, toast, openModal, busy, platformShort } from './ui.js';
import { icon } from './icons.js';
import { state } from './state.js';
import { mountSurface, closeOperation } from './operations.js';

// PROVISIONING: the target dialog and the provisioning operation drawer.
// Phase 1 is a research build: the controller launches the app and asks the operator what the television shows.
// No e-mail, password or token is ever sent to a device from here.

export const STATE_WORD = {
  QUEUED: ['Queued', 'grey'], LAUNCHING_APP: ['Launching app', 'amber'], WAITING_FOR_APP: ['Waiting for app', 'amber'],
  DETECTING_AUTH_STATE: ['Checking sign-in', 'amber'], ALREADY_AUTHENTICATED: ['Signed in', 'green'], LOGIN_REQUIRED: ['Sign-in required', 'amber'],
  DETECTING_LOGIN_METHOD: ['Checking sign-in method', 'amber'], WAITING_FOR_TEXT_FIELD: ['Waiting for text field', 'amber'],
  ENTERING_USERNAME: ['Entering e-mail', 'amber'], ENTERING_PASSWORD: ['Entering password', 'amber'],
  WAITING_FOR_DEVICE_CODE: ['Waiting for code', 'amber'], DEVICE_CODE_AVAILABLE: ['Code recorded', 'amber'],
  WAITING_FOR_AUTHORIZATION: ['Waiting for authorisation', 'amber'], AUTHORIZING: ['Authorising', 'amber'],
  WAITING_FOR_PROFILE: ['Waiting for profile', 'amber'], SELECTING_PROFILE: ['Selecting profile', 'amber'], VERIFYING: ['Verifying', 'amber'],
  SUCCESS: ['Confirmed', 'green'], REQUIRES_USER_ACTION: ['Requires action', 'amber'], FAILED: ['Failed', 'red'], CANCELLED: ['Cancelled', 'grey'],
};
const SCREEN_LABEL = { HOME: 'Signed in, home screen', PROFILE_PICKER: 'Profile picker', SIGN_IN: 'Sign-in screen', USERNAME_FIELD_READY: 'Username field ready, type it', PASSWORD_FIELD_READY: 'Password field ready, type it', ACTIVATION_CODE: 'Activation code', ERROR: 'Error', OTHER: 'Something else' };

// ---- dialog: choose the target ------------------------------------------------------------- //
export function openProvisionDialog(appId, appName, onStarted) {
  let mode = state.selection.size ? 'selected' : 'all';
  let groupId = (state.groups[0] || {}).id || null;
  let conc = '';
  const counts = h('div', { class: 'prov-counts', 'aria-live': 'polite' });
  const groupSel = h('select', { 'aria-label': 'Group', onchange: (e) => { groupId = Number(e.target.value); preview(); } },
    state.groups.map((g) => h('option', { value: g.id, text: `${g.name} (${g.member_count})` })));
  const concSel = h('select', { 'aria-label': 'Concurrency', onchange: (e) => { conc = e.target.value; } },
    [['', 'Automatic'], ['2', '2 at a time'], ['3', '3 at a time'], ['4', '4 at a time'], ['5', '5 at a time']].map(([v, t]) => h('option', { value: v, text: t })));
  const body = () => ({ app_id: appId, mode, device_ids: mode === 'selected' ? [...state.selection] : [], group_ids: mode === 'group' && groupId ? [groupId] : [],
    concurrency: conc ? Number(conc) : null });
  let total = 0;
  const start = h('button', { class: 'btn primary', type: 'button', text: 'Start provisioning', disabled: true, onclick: (e) => busy(e.currentTarget, async () => {
    try {
      const r = await api.post('/provisioning/operations', body());
      m.close();
      openProvisionDrawer(r.operation);
      if (onStarted) onStarted(r.operation);
    } catch (err) { toast(err.message, 'error', 5000); }
  }) });
  async function preview() {
    groupSel.hidden = mode !== 'group';
    clear(counts);
    if ((mode === 'selected' && !state.selection.size) || (mode === 'group' && !groupId)) {
      total = 0; start.disabled = true;
      counts.append(h('span', { class: 'faint', text: mode === 'group' ? 'Create a group on the Groups page first.' : 'No devices are selected. Select them on the Devices page.' }));
      return;
    }
    try {
      const r = await api.post('/provisioning/targets', body());
      total = r.total; start.disabled = !total;
      counts.append(h('b', { text: String(r.total) }), ` compatible device${r.total === 1 ? '' : 's'}`,
        ...r.by_platform.map((p) => h('span', { class: 'prov-count' }, h('b', { text: String(p.count) }), ` ${p.label}`)),
        r.skipped ? h('span', { class: 'faint', text: ` · ${r.skipped} skipped (not supported)` }) : null);
    } catch (e) { total = 0; start.disabled = true; counts.append(h('span', { class: 'bad', text: e.message })); }
  }
  const radio = (v, label, extra) => h('label', { class: 'prov-radio' },
    h('input', { type: 'radio', name: 'prov-target', checked: mode === v, onchange: () => { mode = v; preview(); } }), h('span', { text: label }), extra || null);
  const m = openModal({
    title: `Provision ${appName}`,
    body: [
      h('div', { class: 'prov-note', text: 'Research build: the controller launches the application on each television and asks you what is displayed. No e-mail or password is sent to any device.' }),
      h('div', { class: 'kv-label', text: 'Target' }),
      radio('selected', `Selected devices (${state.selection.size})`),
      radio('group', 'Group', groupSel),
      radio('all', 'All compatible devices'),
      counts,
      h('div', { class: 'kv-label', text: 'Concurrency', style: { marginTop: '12px' } }), concSel,
    ],
    footer: [h('button', { class: 'btn quiet', type: 'button', text: 'Cancel', onclick: () => m.close() }), start],
  });
  preview();
}

// ---- drawer: one provisioning operation ----------------------------------------------------- //
export function openProvisionDrawer(initial) {
  let op = initial, timer = null, closed = false;
  const rows = new Map();          // device_id -> { el, sig }
  const count = h('div', { class: 'op-count' });
  const bar = h('div', { class: 'op-bar' }, h('i'));
  const tally = h('div', { class: 'op-tally' });
  const list = h('div', { class: 'op-list', role: 'table', 'aria-label': 'Per-device provisioning state' });
  const pauseBtn = h('button', { class: 'btn small', type: 'button', text: 'Pause', onclick: () => act(op.state === 'paused' ? 'resume' : 'pause') });
  const cancelBtn = h('button', { class: 'btn small danger', type: 'button', text: 'Cancel', onclick: () => act('cancel') });
  const retryBtn = h('button', { class: 'btn small', type: 'button', onclick: () => act('retry-failed') }, icon('refresh', 13), 'Retry failed');
  const el = h('aside', { class: 'drawer ops prov', role: 'dialog', 'aria-label': `${op.app_name} provisioning` },
    h('div', { class: 'drawer-head' },
      h('div', { style: { minWidth: 0, flex: 1 } }, h('h2', { text: `${op.app_name} provisioning` }),
        h('div', { class: 'sub', text: `Up to ${op.concurrency} devices at once. Each device is handled on its own.` })),
      h('button', { class: 'btn quiet icon', type: 'button', 'aria-label': 'Close', title: 'Close (Esc)', onclick: () => closeOperation() }, icon('close', 15))),
    h('div', { class: 'op-top' }, count, bar, tally),
    h('div', { class: 'drawer-body op-body' },
      h('div', { class: 'op-row prov-row op-hd', role: 'row' }, h('span', { text: 'Device' }), h('span', { text: 'Platform' }), h('span', { text: 'State' })), list),
    h('div', { class: 'drawer-foot' }, pauseBtn, retryBtn, h('span', { class: 'spacer' }), cancelBtn));
  mountSurface({ el, onClose: () => { closed = true; clearTimeout(timer); } });

  async function act(name) {
    try { op = (await api.post(`/provisioning/operations/${op.id}/${name}`)).operation; paint(); }
    catch (e) { toast(e.message, 'error', 4500); }
  }
  async function answer(deviceId, answer, code, mins) {
    try { await api.post(`/provisioning/operations/${op.id}/devices/${deviceId}/answer`, { answer, code: code || null, expires_minutes: mins || null }); await poll(); }
    catch (e) { toast(e.message, 'error', 4500); }
  }
  function checkpointBox(d) {
    const c = d.checkpoint;
    const box = h('div', { class: 'prov-cp' }, h('div', { class: 'prov-cp-q', text: c.prompt }));
    if (c.kind === 'ACTIVATION_CODE') {
      const inp = h('input', { type: 'text', maxLength: 16, placeholder: 'Code shown on the TV', autocomplete: 'off', spellcheck: false, 'aria-label': `Activation code for ${d.name}`, class: 'mono' });
      const mins = h('input', { type: 'number', min: '1', max: '240', value: '15', 'aria-label': 'Minutes the code stays valid', class: 'prov-mins', title: 'Minutes the code stays valid' });
      const go = () => { if (inp.value.trim()) answer(d.device_id, 'CODE', inp.value.trim(), Number(mins.value) || null); };
      inp.addEventListener('keydown', (e) => { if (e.key === 'Enter') go(); });
      box.append(h('div', { class: 'prov-cp-code' }, inp, mins, h('span', { class: 'faint sm', text: 'min' }), h('button', { class: 'btn small primary', type: 'button', text: 'Submit code', onclick: go })));
      box.append(h('div', { class: 'faint', text: 'Type the code the television shows. It is kept with this device until it expires and is not sent anywhere.' }));
    } else {
      box.append(h('div', { class: 'prov-cp-opts' }, (c.options || []).map((o) => h('button', { class: 'btn small', type: 'button', text: SCREEN_LABEL[o] || o, onclick: () => answer(d.device_id, o) }))));
    }
    return box;
  }
  function paint() {
    const s = op.summary;
    count.replaceChildren(h('b', { text: String(op.complete) }), ` / ${op.total} complete`);
    bar.firstChild.style.width = `${op.total ? (op.complete / op.total) * 100 : 0}%`;
    clear(tally);
    [['successful', 'Successful', 'green'], ['in_progress', 'In progress', ''], ['requires_attention', 'Requires attention', 'amber'], ['failed', 'Failed', 'red']]
      .forEach(([k, l, c]) => tally.append(h('span', { class: `op-t ${c}` }, h('b', { text: String(s[k]) }), ` ${l.toLowerCase()}`)));
    pauseBtn.textContent = op.state === 'paused' ? 'Resume' : 'Pause';
    pauseBtn.disabled = op.state === 'cancelled' || op.state === 'completed';
    cancelBtn.disabled = op.state === 'cancelled' || (op.state === 'completed' && !s.requires_attention);
    retryBtn.hidden = !s.failed; retryBtn.lastChild.textContent = `Retry failed (${s.failed})`;
    for (const d of op.devices) {
      let r = rows.get(d.device_id);
      if (!r) {
        r = { sig: '', el: h('div', { class: 'prov-item', role: 'row' }) };
        r.main = h('div', { class: 'op-row prov-row' }, h('span', { class: 'op-name', text: d.name, title: d.account ? `${d.name} · ${d.account.name}` : d.name }), h('span', { class: 'faint', text: platformShort(d.provider) }), h('span', { class: 'op-res' }, h('span', { class: 'dot grey' }), h('span', { class: 'op-word' }), h('span', { class: 'op-detail' })));
        r.slot = h('div'); r.el.append(r.main, r.slot);
        rows.set(d.device_id, r); list.append(r.el);
      }
      const [word, color] = STATE_WORD[d.state] || [d.state, 'grey'];
      r.main.querySelector('.dot').className = `dot ${color}`;
      const w = r.main.querySelector('.op-word'); w.textContent = word; w.className = `op-word ${color}`;
      const det = d.state === 'SUCCESS' ? (d.credentials_sent ? 'Credentials typed. Confirmed by operator.' : 'Confirmed by operator. Which account was not verified.') : d.state === 'FAILED' ? (d.detail || d.error_code || '') : d.checkpoint ? '' : (d.detail || '');
      const dt = r.main.querySelector('.op-detail'); dt.textContent = d.account && d.state !== 'FAILED' && !d.checkpoint && !d.detail ? d.account.name : det; dt.title = det;
      r.main.classList.toggle('bad', d.state === 'FAILED');
      const sig = d.checkpoint ? `${d.checkpoint.kind}|${d.checkpoint.prompt}|${d.state}` : '';
      if (sig !== r.sig) { r.sig = sig; clear(r.slot); if (d.checkpoint) r.slot.append(checkpointBox(d)); }
    }
  }
  async function poll() {
    if (closed) return;
    try { op = (await api.get(`/provisioning/operations/${op.id}`)).operation; paint(); } catch (e) { /* keep last view */ }
    if (!closed) timer = setTimeout(poll, op.state === 'running' ? 900 : 2500);
  }
  paint();
  timer = setTimeout(poll, 700);
}
