import { api } from './api.js';
import { h, toast, confirmDialog } from './ui.js';
import { loadDevices } from './state.js';
import { openPairModal } from './pairing.js';

// ONE reading of a device's pairing state for every page (Devices table, drawer, discovery, queue). The server decides;
// this only maps it to what the operator sees. Apple TV has paired / not paired / unknown; Google TV also has failure states.
export function pairState(d) {
  const s = d.pairing_state;
  if (s) {
    if (s === 'PAIRED') return { key: 'PAIRED', label: d.pairing_label || 'Paired', detail: d.pairing_detail || '' };
    if (s === 'UNPAIRED') return { key: 'UNPAIRED', label: 'Not paired', detail: d.pairing_detail || '' };
    if (s === 'PAIRING' || s === 'VERIFYING') return { key: 'BUSY', label: d.pairing_label || 'Pairing…', detail: d.pairing_detail || '' };
    return { key: 'FAILED', label: d.pairing_label || 'Pairing failed', detail: d.pairing_detail || '' };
  }
  if (d.paired === true) return { key: 'PAIRED', label: 'Paired', detail: '' };
  if (d.paired === false) return { key: 'UNPAIRED', label: 'Not paired', detail: '' };
  return { key: 'UNKNOWN', label: 'Unknown', detail: '' };
}
export const needsPairing = (d) => { const k = pairState(d).key; return k === 'UNPAIRED' || k === 'FAILED'; };

// The one entry point every page uses to start pairing; the device list is refreshed afterwards so rows update live.
export function pairDevice(d, after) {
  return openPairModal({ name: d.room_name || d.name, ip: d.ip, provider: d.provider, onPaired: async () => { await loadDevices(); if (after) after(); } });
}

// Advanced actions live behind a small menu and always ask first.
export function forgetPairing(d, after) {
  confirmDialog({ title: 'Forget pairing', message: `Forget the pairing for ${d.room_name}? The device will need to be paired again before it can be controlled.`, confirmLabel: 'Forget pairing', danger: true })
    .then(async (ok) => {
      if (!ok) return;
      try { await api.post(`/devices/${d.id}/forget-pairing`, { confirm: true }); toast('Pairing forgotten', 'ok'); await loadDevices(); if (after) after(); }
      catch (e) { toast(e.message, 'error', 5000); }
    });
}
export function rePair(d, after) {
  confirmDialog({ title: 'Re-pair device', message: `Pair ${d.room_name} again? A new code will be shown on the device.`, confirmLabel: 'Re-pair' })
    .then((ok) => { if (ok) pairDevice(d, after); });
}
