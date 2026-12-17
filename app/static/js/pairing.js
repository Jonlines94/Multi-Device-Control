import { api } from './api.js';
import { h, openModal, spinner, methodLabel } from './ui.js';

// GUI-driven pairing for either platform. The PIN / code goes browser -> server -> device; the
// resulting credentials stay server-side and never come back here.
//   APPLE_TV    Companion pairing: START PAIRING, then the PIN shown on the Apple TV.
//   ANDROID_TV  PAIR DEVICE, "Connecting...", a 6-character code appears on the television, PAIR, PAIRED.
// Safe, plain-language reasons. Server messages are already status words (never Python errors); technical detail stays in Diagnostics.
export function pairingReason(e) {
  const code = (e && e.code) || '';
  const msg = String((e && e.message) || '');
  if (/could not be saved|cannot be saved/i.test(msg)) return ['Credential could not be saved', 'Check that the data folder on this computer is writable, then try again.'];
  if (code === 'PAIRING_NOT_VERIFIED') return ['Authenticated connection failed', 'The code was accepted but the connection could not be verified. Try again.'];
  if (code === 'BAD_REQUEST') return ['Check the code', 'Enter the code exactly as shown on the television.'];
  if (/TIMEOUT|EXPIRED|NOT_FOUND|SESSION/i.test(code) || /timed out|expired|no pairing/i.test(msg)) return ['Pairing timed out', 'Start again so a new code is shown on the television.'];
  if (code === 'OFFLINE') return ['The device is offline', 'Check that it is powered on and reachable, then try again.'];
  if (code === 'PAIRING_FAILED') return ['Incorrect code', 'Check the code shown on the television and try again.'];
  return ['Pairing failed', msg ? msg.charAt(0) + msg.slice(1).toLowerCase() : ''];
}

export function openPairModal({ name, ip, onPaired, provider = 'APPLE_TV' }) {
  const droid = provider === 'ANDROID_TV';
  const what = droid ? 'the television' : 'the Apple TV';
  let sessionId = null;
  let phase = 'intro';
  let pairInfo = '';
  let modal;

  const status = h('div');
  const pin = h('input', { type: 'text', class: 'pin-input', inputMode: droid ? 'text' : 'numeric', maxLength: droid ? 6 : 8, autocomplete: 'off', autocapitalize: droid ? 'characters' : 'off', spellcheck: false,
    placeholder: droid ? '______' : '', 'aria-label': droid ? 'Code displayed on the television' : 'PIN displayed on Apple TV' });
  const startBtn = h('button', { class: 'btn primary', type: 'button', text: 'Start pairing', onclick: start });
  const finishBtn = h('button', { class: 'btn primary', type: 'button', text: droid ? 'PAIR' : 'Complete pairing', onclick: finish });
  const cancelBtn = h('button', { class: 'btn quiet', type: 'button', text: 'Cancel', onclick: () => modal.close() });
  const retryBtn = h('button', { class: 'btn primary', type: 'button', text: 'Try again', onclick: () => render('intro') });
  const doneBtn = h('button', { class: 'btn primary', type: 'button', text: 'Done', onclick: () => modal.close() });

  const pinField = h('div', { class: 'field hidden' },
    pin);

  function render(next, banner) {
    phase = next;
    status.replaceChildren();
        pinField.classList.toggle('hidden', next !== 'pin');
    const set = (...btns) => modal && modal.setFooter(...btns);
    if (next === 'intro') {
      status.append(h('div', { class: 'pair-lead', text: droid ? 'A pairing code will appear on the television.' : 'A PIN will appear on the Apple TV.' }));
      set(cancelBtn, startBtn);
    } else if (next === 'starting') {
      status.append(h('div', { class: 'notice info' }, spinner(), droid ? ' Connecting…' : ' Contacting the Apple TV…'));
      set(cancelBtn);
    } else if (next === 'pin') {
      status.append(h('div', { class: 'pair-lead', text: droid ? 'Code displayed on the television' : 'Enter the PIN displayed on the Apple TV' }));
      set(cancelBtn, finishBtn);
      setTimeout(() => pin.focus(), 30);
    } else if (next === 'finishing') {
      status.append(h('ol', { class: 'pair-steps' },
        h('li', { class: 'done', text: 'Code sent' }),
        h('li', { class: 'now' }, spinner(), ' Verifying credential and connecting…'),
        h('li', { class: 'todo', text: 'Paired' })));
      set();
    } else if (next === 'success') {
      status.append(h('ol', { class: 'pair-steps' }, h('li', { class: 'done', text: 'Code accepted' }), h('li', { class: 'done', text: 'Credential verified' }), h('li', { class: 'done', text: 'Connected' })),
        h('div', { class: 'result-banner green', text: 'PAIRED ✓' }),
        h('p', { class: 'dim', text: 'The pairing is stored on this computer and survives a restart.', style: { textAlign: 'center' } }));
      set(doneBtn);
    } else if (next === 'error') {
      const [why, hint] = banner || ['Pairing failed', ''];
      status.append(h('div', { class: 'result-banner red', text: 'PAIRING FAILED' }), h('div', { class: 'pair-why', text: why }), hint ? h('div', { class: 'dim', text: hint, style: { textAlign: 'center' } }) : null);
      set(cancelBtn, retryBtn);
    }
  }

  async function start() {
    render('starting');
    try {
      const data = await api.post('/pair/start', droid ? { ip, provider } : { ip, protocol: 'companion' });
      sessionId = data.session_id;
      pin.value = '';
      pairInfo = droid ? (data.device && data.device.name) || '' : [methodLabel(data.method), data.port ? `service port ${data.port}` : null].filter(Boolean).join(' · ');
      render('pin');
      if (!droid && !data.device_provides_pin) {
        status.append(h('div', { class: 'notice', text: 'This Apple TV did not announce an on-screen PIN. Enter the PIN configured for pairing.', style: { marginTop: '10px' } }));
      }
    } catch (e) { render('error', pairingReason(e)); }
  }

  async function finish() {
    const value = droid ? pin.value.trim().toUpperCase() : pin.value.trim();
    if (!value) { pin.focus(); return; }
    render('finishing');
    try {
      await api.post('/pair/finish', { session_id: sessionId, pin: value });
      sessionId = null;
      render('success');
      if (onPaired) onPaired();
    } catch (e) { sessionId = null; render('error', pairingReason(e)); }
  }

  pin.addEventListener('keydown', (e) => { if (e.key === 'Enter') finish(); });

  modal = openModal({
    title: `Pair ${name || (droid ? 'Google TV' : 'Apple TV')}`, name: ip, sub: null,
    body: [pinField, status],
    footer: [],
    onClose: () => { if (sessionId) api.post('/pair/cancel', { session_id: sessionId }).catch(() => {}); },
  });
  render('intro');
  return modal;
}
