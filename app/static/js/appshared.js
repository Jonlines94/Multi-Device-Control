import { api } from './api.js';
import { h, clear, toast, busy, openModal, confirmDialog, timeAgo, platformShort } from './ui.js';
import { state, deviceById, loadDevices } from './state.js';
import { needsPairing, pairDevice } from './pairstate.js';
import { openProvisionDrawer } from './provision.js';

// Shared pieces for streaming-account work: readiness vocabulary, the one sign-in entry point, the "what do you see" dialog,
// and the per-device Applications section (used by the device drawer and the readiness matrix).
// EXPECTED is never drawn like VERIFIED, and nothing here infers a sign-in state the controller cannot read.

export const STATE = {
  UNKNOWN: ['Unknown', 'grey'], NOT_INSTALLED: ['Not installed', 'grey'], INSTALLED: ['Installed', 'grey'],
  SIGN_IN_REQUIRED: ['Sign-in required', 'amber'], ACTIVATION_REQUIRED: ['Activation required', 'amber'], MFA_REQUIRED: ['Extra verification', 'amber'],
  USER_ACTION_REQUIRED: ['Action required', 'amber'], PROVISIONING: ['Provisioning', 'amber'], VERIFYING: ['Verifying', 'amber'],
  READY_EXPECTED: ['Expected, not verified', 'accent'], READY_VERIFIED: ['Verified', 'green'], ERROR: ['Error', 'red'], UNSUPPORTED: ['Not available', 'grey'],
};
export const GLYPH = { verified: '●', expected: '◐', attention: '!', none: '—', unknown: '?' };
export const glyphKind = (c) => (c.state === 'NOT_INSTALLED' ? 'none' : c.attention ? 'attention' : c.glyph || 'unknown');
export function glyph(c) {
  const k = glyphKind(c);
  return h('span', { class: `ag ${k}`, text: GLYPH[k] || '?', 'aria-hidden': 'true' });
}
export const stateWord = (c) => (STATE[c.state] || [c.state, 'grey'])[0] + (c.stale && c.state === 'READY_VERIFIED' ? ' (needs re-verification)' : '');
export const LEGEND = [['verified', 'Verified'], ['expected', 'Expected, needs verification'], ['attention', 'Attention'], ['none', 'Not installed / not available'], ['unknown', 'Unknown']];
export function legend() {
  return h('div', { class: 'ag-legend', role: 'note' }, LEGEND.map(([k, t]) => h('span', null, h('span', { class: `ag ${k}`, text: GLYPH[k] }), ` ${t}`)));
}

// ---- the one sign-in entry point ------------------------------------------------------------- //
// A device that is not paired shows PAIR DEVICE TO CONTINUE, uses the same pairing dialog as every other page, and returns here.
export async function startSignIn(appId, deviceIds, opts = {}) {
  const { mode = 'devices', concurrency = null, onStarted } = opts;
  try {
    const r = await api.post('/apps/sign-in', { app_id: appId, device_ids: deviceIds, mode, concurrency });
    if (r.skipped && r.skipped.length) {
      const why = { NEEDS_PAIRING: 'not paired', UNSUPPORTED_PLATFORM: 'not supported', NO_ACCOUNT_ASSIGNED: 'no account assigned' };
      toast(`${r.skipped.length} skipped: ${r.skipped.slice(0, 3).map((x) => `${x.name} (${why[x.reason] || x.reason})`).join(', ')}${r.skipped.length > 3 ? '…' : ''}`, 'warn', 6500);
    }
    openProvisionDrawer(r.operation);
    if (onStarted) onStarted(r.operation);
    return r;
  } catch (e) {
    if (e.code === 'NEEDS_PAIRING') {
      const d = deviceById(deviceIds[0]);
      if (d) { pairDevice(d, () => startSignIn(appId, deviceIds, opts)); return null; }
    }
    toast(e.message, 'error', 6500);
    return null;
  }
}

// ---- "what is the television showing?" -------------------------------------------------------- //
const SEE = [
  ['VERIFIED', 'Signed in and working', 'The application is open on the signed-in account.'],
  ['SIGNED_OUT', 'A sign-in screen', 'The application asks for an account.'],
  ['ACTIVATION_REQUIRED', 'An activation code', 'The television shows a code or QR code to use on another device.'],
  ['MFA_REQUIRED', 'Extra verification', 'A code, e-mail or approval step is waiting for a person.'],
  ['USER_ACTION', 'Something else needs a person', 'For example a profile choice, a terms screen or a payment problem.'],
  ['NOT_INSTALLED', 'The application is not installed', 'It is not on this device. Install it from the store first.'],
];
export function openObserveDialog(deviceId, appId, appName, done) {
  const dev = deviceById(deviceId);
  let pick = null;
  const list = h('div', { class: 'see-list', role: 'radiogroup', 'aria-label': 'What the television shows' });
  const save = h('button', { class: 'btn primary', type: 'button', text: 'Record', disabled: true });
  SEE.forEach(([k, t, d]) => list.append(h('label', { class: 'see-opt' },
    h('input', { type: 'radio', name: 'see', onchange: () => { pick = k; save.disabled = false; } }),
    h('span', null, h('b', { text: t }), h('span', { class: 'faint', text: d })))));
  const m = openModal({
    title: `${appName} on ${dev ? dev.room_name : 'this device'}`,
    body: [h('p', { class: 'faint', style: { marginTop: 0 }, text: 'Look at the television and say what it shows. The controller cannot read this from the device, so the record says an operator confirmed it.' }), list],
    footer: [h('button', { class: 'btn quiet', type: 'button', text: 'Cancel', onclick: () => m.close() }), save],
  });
  save.onclick = () => busy(save, async () => {
    try {
      const path = pick === 'NOT_INSTALLED' ? `state=NONE&installed=false` : `state=${pick}&installed=true`;
      await api.post(`/apps/devices/${deviceId}/${appId}/observation?${path}`);
      m.close(); toast('Recorded', 'ok'); if (done) done();
    } catch (e) { toast(e.message, 'error', 5000); }
  });
}

// ---- per-device Applications section ---------------------------------------------------------- //
export function createDeviceApps(deviceId) {
  const el = h('div', { class: 'dapps' });
  let data = null, dead = false;
  async function load() {
    try { data = await api.get(`/apps/devices/${deviceId}`); } catch (e) { if (!dead) { clear(el); el.append(h('div', { class: 'faint', text: e.message })); } return; }
    if (!dead) draw();
  }
  const unpaired = () => { const d = deviceById(deviceId); return d ? needsPairing(d) : data && data.paired === false; };
  function actions(c) {
    const box = h('span', { class: 'dapp-act' });
    const st = c.state;
    const acct = c.expected_account;
    if (!acct) { box.append(h('a', { class: 'btn small quiet', href: '#/accounts', text: 'Assign account' })); return box; }
    if (st === 'PROVISIONING' || st === 'VERIFYING') {
      box.append(h('button', { class: 'btn small', type: 'button', text: 'View', onclick: async () => {
        try { const r = await api.get(`/provisioning/operations/latest?app_id=${c.app_id}`); if (r.operation) openProvisionDrawer(r.operation); } catch (e) { toast(e.message, 'error'); } } }));
      return box;
    }
    if (st === 'UNSUPPORTED') return box;
    if (unpaired() && st !== 'NOT_INSTALLED') {
      box.append(h('button', { class: 'btn small primary', type: 'button', text: 'Pair device to continue', onclick: () => { const d = deviceById(deviceId); if (d) pairDevice(d, load); } }));
      return box;
    }
    if (st !== 'NOT_INSTALLED') {
      box.append(h('button', { class: 'btn small ' + (c.attention || st === 'INSTALLED' || st === 'UNKNOWN' ? 'primary' : ''), type: 'button', text: 'Sign in', onclick: () => startSignIn(c.app_id, [deviceId], { onStarted: () => setTimeout(load, 1500) }) }));
    }
    if (st === 'READY_EXPECTED' || st === 'READY_VERIFIED') {
      box.append(h('button', { class: 'btn small', type: 'button', text: st === 'READY_VERIFIED' ? 'Verify again' : 'Verify', onclick: async () => {
        if (await confirmDialog({ title: `Verify ${c.name}`, message: `Is ${c.name} open and signed in as ${acct.name} on this television right now? This is recorded as confirmed by an operator.`, confirmLabel: 'Yes, verified' })) {
          try { await api.post(`/apps/devices/${deviceId}/${c.app_id}/observation?state=VERIFIED&installed=true`); load(); } catch (e) { toast(e.message, 'error'); } } } }));
    }
    box.append(h('button', { class: 'btn small quiet', type: 'button', text: c.attention || st === 'NOT_INSTALLED' ? 'Resolve' : 'Record', onclick: () => openObserveDialog(deviceId, c.app_id, c.name, load) }));
    return box;
  }
  function draw() {
    clear(el);
    const rows = data.applications;
    const d = deviceById(deviceId);
    const head = h('div', { class: 'dapps-head' });
    if (d && d.provider === 'APPLE_TV') {
      head.append(h('button', { class: 'btn small quiet', type: 'button', text: 'Check installed', title: 'Read the installed applications from this Apple TV', onclick: (e) => busy(e.currentTarget, async () => {
        try { await api.post(`/apps/devices/${deviceId}/refresh`); await load(); } catch (err) { if (err.code === 'NEEDS_PAIRING') { if (d) pairDevice(d, load); } else toast(err.message, 'error', 5000); } }) }));
    }
    if (!rows.length) { el.append(h('div', { class: 'faint', text: 'No streaming accounts are assigned to this device yet.' }), h('a', { class: 'btn small', href: '#/accounts', text: 'Assign accounts' })); return; }
    el.append(head);
    rows.forEach((c) => {
      const [word, color] = STATE[c.state] || [c.state, 'grey'];
      el.append(h('div', { class: `dapp ${c.attention ? 'attn' : ''}` },
        h('div', { class: 'dapp-main' },
          glyph(c),
          h('div', { class: 'dapp-t' }, h('div', { class: 'dapp-name', text: c.name }),
            h('div', { class: 'faint sm', text: c.expected_account ? `Expected: ${c.expected_account.name}` : 'No account assigned' }))),
        h('div', { class: 'dapp-s' }, h('span', { class: `sw ${color}`, text: stateWord(c) }),
          h('div', { class: 'faint sm', text: c.last_verified_at ? `Verified ${timeAgo(c.last_verified_at)}` : c.reason || '' })),
        actions(c)));
    });
    el.append(legend());
    const h0 = (data.history || [])[0];
    if (h0) el.append(h('div', { class: 'faint sm', text: `Last attempt: ${h0.app_id} · ${String(h0.result || '').replaceAll('_', ' ').toLowerCase()} · ${timeAgo(h0.started_at)}` }));
  }
  load();
  return { el, refresh: load, destroy() { dead = true; } };
}
