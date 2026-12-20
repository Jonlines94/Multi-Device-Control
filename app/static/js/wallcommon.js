import { h } from './ui.js';
import { hasCap } from './state.js';

// Shared by the wall tiles and the expanded view. Everything is derived from the CENTRAL device state
// (state.devices, refreshed by the app every few seconds): the wall adds no polling of its own.
export const STATUS_COLOR = { ONLINE: 'green', OFFLINE: 'red', CONNECTING: 'amber', WARNING: 'amber', UNKNOWN: 'grey' };

export function tileStatus(d) {
  const st = String(d.status || 'unknown').toLowerCase();
  const hs = d.health && d.health.state;
  if (st === 'online') return hs === 'WARNING' || hs === 'CRITICAL' ? 'WARNING' : 'ONLINE';
  if (st === 'connecting' || st === 'reconnecting') return 'CONNECTING';
  if (st === 'offline') return 'OFFLINE';
  return 'UNKNOWN';
}

export const statusDot = (st) => h('span', { class: 'wst', title: st }, h('span', { class: `dot ${STATUS_COLOR[st] || 'grey'}` }), h('span', { class: 'wst-t', text: st }));

// The current application is shown only where the platform can report it; otherwise nothing at all.
export function appText(d) {
  if (!hasCap(d, 'CURRENT_APP')) return '';
  if (d.power_state === 'STANDBY') return 'STANDBY';            // 0.22.0: a Google TV reports when it is asleep
  return d.current_app ? d.current_app : 'APP UNKNOWN';
}
